#!/usr/bin/env python3
"""Passive MQTT-to-Prometheus monitor for a multi-channel MMDVM station."""

from __future__ import annotations

import argparse
from collections import deque
import importlib
import json
import logging
import math
import mimetypes
import os
import sqlite3
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import paho.mqtt.client as mqtt
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, generate_latest

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

LOG = logging.getLogger("mmdvm-monitor")


@dataclass
class ChannelState:
    channel: int
    name: str
    mode: str
    network: str
    enabled: bool
    rx_frequency_hz: int = 0
    tx_frequency_hz: int = 0
    state: str = "idle"
    slot: int = 0
    source: str = ""
    destination: str = ""
    origin: str = ""
    rssi: float | None = None           # live, only while receiving over the air
    ber: float | None = None            # live, only while receiving over the air
    has_ber: bool = True                # FM is analog: no BER
    rf_ber: float | None = None         # last completed over-the-air call
    rf_rssi: float | None = None
    rf_at: float | None = None
    rf_source: str = ""
    rf_snr: float | None = None
    # SDR levels from MMDVM-Multi (once a second); dBm needs Multi's LevelReference
    level_dbfs: float | None = None
    level_dbm: float | None = None
    level_at: float | None = None
    noise_floor_dbfs: float | None = None
    noise_floor_dbm: float | None = None
    noise_floor_quiet_dbm: float | None = None   # channel idle and station not transmitting
    noise_floor_tx_dbm: float | None = None      # channel idle while the station transmits
    snr: float | None = None                     # live, only while receiving over the air
    rssi_from_host: bool = False
    started_at: float | None = None
    last_activity: float | None = None
    last_message: float | None = None
    host_up: bool = False
    iq_up: bool = False
    gateway_up: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def public(self, now: float) -> dict[str, Any]:
        value = asdict(self)
        value["duration"] = round(now - self.started_at, 1) if self.started_at else 0.0
        return value


@dataclass
class SessionState:
    channel: int
    slot: int
    state: str = "idle"
    origin: str = ""
    source: str = ""
    destination: str = ""
    started_at: float | None = None
    accounted_at: float | None = None
    last_message: float | None = None
    rssi: float | None = None
    ber: float | None = None
    level_sum: float = 0.0          # linear channel power while receiving over the air
    level_count: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def public(self, now: float) -> dict[str, Any]:
        value = asdict(self)
        value["duration"] = round(now - self.started_at, 1) if self.started_at else 0.0
        return value


NOISE_WINDOW_SECONDS = 600      # noise floor: low percentile of idle levels over this window
NOISE_PERCENTILE = 0.2
NOISE_MIN_SAMPLES = 10


def percentile(values: list[float], fraction: float) -> float | None:
    if len(values) < NOISE_MIN_SAMPLES:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]


def db_to_power(db: float) -> float:
    return 10.0 ** (db / 10.0)


class Monitor:
    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.lock = threading.RLock()
        self.started_at = time.time()
        self.mqtt_connected = False
        self.channels: dict[int, ChannelState] = {}
        self.sessions: dict[tuple[int, int], SessionState] = {}
        self.calls: deque[dict[str, Any]] = deque(maxlen=int(config["monitor"].get("call_history_size", 500)))
        database_path = config["monitor"].get("database_path", "/var/lib/mmdvm-monitor/calls.db")
        self.db = sqlite3.connect(database_path, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS calls (
            ended_at REAL NOT NULL, channel INTEGER NOT NULL, slot INTEGER NOT NULL,
            mode TEXT NOT NULL, network TEXT NOT NULL, direction TEXT NOT NULL,
            source TEXT NOT NULL, destination TEXT NOT NULL, duration REAL NOT NULL,
            rssi REAL, ber REAL, reason TEXT NOT NULL
        )""")
        self.db.execute("CREATE INDEX IF NOT EXISTS calls_ended_at ON calls(ended_at)")
        if "snr" not in [row[1] for row in self.db.execute("PRAGMA table_info(calls)")]:
            self.db.execute("ALTER TABLE calls ADD COLUMN snr REAL")
        self.db.commit()
        self.topic_to_channel: dict[str, int] = {}
        self.multi_topic = config["monitor"].get("multi_topic", "mmdvm-multi/json")
        self.multi_levels: dict[str, Any] = {}
        # per channel: (time, dBFS, station transmitting) while the channel itself is idle
        self.idle_levels: dict[int, deque[tuple[float, float, bool]]] = {}
        self.decoders: dict[int, Callable[[dict[str, Any]], dict[str, Any] | None]] = {}
        for item in config["channels"]:
            state = ChannelState(
                channel=int(item["id"]), name=item["name"], mode=item["mode"],
                network=item.get("network", ""), enabled=bool(item.get("enabled", True)),
                rx_frequency_hz=int(item.get("rx_frequency_hz", 0)),
                tx_frequency_hz=int(item.get("tx_frequency_hz", 0)),
                has_ber=item["mode"].upper() != "FM",
            )
            self.channels[state.channel] = state
            self.idle_levels[state.channel] = deque()
            slots = (1, 2) if state.mode.upper() == "DMR" else (0,)
            for slot in slots:
                self.sessions[(state.channel, slot)] = SessionState(state.channel, slot)
            self.topic_to_channel[item["mqtt_topic"]] = state.channel
            if item.get("decoder"):
                self.decoders[state.channel] = self._load_decoder(item["decoder"])

        self._load_last_rf_calls()

        self.registry = CollectorRegistry()
        labels = ["channel", "mode", "network"]
        self.configured = Gauge("mmdvm_channel_configured", "Configured channel", labels, registry=self.registry)
        self.host_up = Gauge("mmdvm_channel_host_up", "MMDVM Host systemd unit active", ["channel"], registry=self.registry)
        self.iq_up = Gauge("mmdvm_channel_iq_up", "MMDVM IQ systemd unit active", ["channel"], registry=self.registry)
        self.gateway_up = Gauge("mmdvm_channel_gateway_up", "Channel gateway systemd unit active", ["channel"], registry=self.registry)
        self.mqtt_up = Gauge("mmdvm_channel_mqtt_up", "MQTT transport and Host path are available", ["channel"], registry=self.registry)
        self.mqtt_last_message = Gauge("mmdvm_channel_mqtt_last_message_timestamp_seconds", "Last channel MQTT event timestamp", ["channel"], registry=self.registry)
        self.rx = Gauge("mmdvm_channel_rx_active", "RF-originated session active", ["channel", "slot"], registry=self.registry)
        self.tx = Gauge("mmdvm_channel_tx_active", "Network-originated session active", ["channel", "slot"], registry=self.registry)
        self.rssi = Gauge("mmdvm_channel_rssi_dbm", "Live RSSI in dBm, present only while receiving over the air", ["channel", "slot"], registry=self.registry)
        self.ber = Gauge("mmdvm_channel_ber_percent", "Live BER in percent, present only while receiving over the air", ["channel", "slot"], registry=self.registry)
        self.rf_ber = Gauge("mmdvm_channel_last_rf_ber_percent", "Average BER of the last completed over-the-air call", ["channel"], registry=self.registry)
        self.rf_rssi = Gauge("mmdvm_channel_last_rf_rssi_dbm", "Average RSSI of the last completed over-the-air call", ["channel"], registry=self.registry)
        self.rf_at = Gauge("mmdvm_channel_last_rf_ber_timestamp_seconds", "When the last over-the-air call with a BER ended", ["channel"], registry=self.registry)
        self.last_activity = Gauge("mmdvm_channel_last_activity_timestamp_seconds", "Last activity Unix timestamp", ["channel"], registry=self.registry)
        self.duration = Gauge("mmdvm_channel_call_duration_seconds", "Current call duration", ["channel", "slot"], registry=self.registry)
        traffic_labels = ["channel", "slot", "direction", "mode", "network", "destination"]
        self.traffic_seconds = Counter("mmdvm_channel_traffic_seconds", "Observed RX/TX airtime", traffic_labels, registry=self.registry)
        self.calls_total = Counter("mmdvm_channel_calls", "Completed calls", traffic_labels, registry=self.registry)
        self.last_call = Gauge("mmdvm_channel_last_call_timestamp_seconds", "Last completed call timestamp", ["channel", "slot", "direction"], registry=self.registry)
        self.level_dbfs = Gauge("mmdvm_channel_level_dbfs", "Channel power from the SDR, 1 s average, dBFS (calibration-free)", ["channel"], registry=self.registry)
        self.level_dbm = Gauge("mmdvm_channel_level_dbm", "Channel power from the SDR, 1 s average, dBm from gains and LevelReference", ["channel"], registry=self.registry)
        self.noise_dbfs = Gauge("mmdvm_channel_noise_floor_dbfs", "Noise floor: 20th percentile of idle channel power over 10 min, dBFS", ["channel"], registry=self.registry)
        self.noise_dbm = Gauge("mmdvm_channel_noise_floor_dbm", "Noise floor in dBm", ["channel"], registry=self.registry)
        self.noise_quiet_dbm = Gauge("mmdvm_channel_noise_floor_quiet_dbm", "Noise floor while the station is not transmitting, dBm", ["channel"], registry=self.registry)
        self.noise_tx_dbm = Gauge("mmdvm_channel_noise_floor_tx_dbm", "Noise floor while the station is transmitting, dBm", ["channel"], registry=self.registry)
        self.snr = Gauge("mmdvm_channel_snr_db", "Live SNR (channel power minus noise floor), present only while receiving over the air", ["channel"], registry=self.registry)
        self.rf_snr = Gauge("mmdvm_channel_last_rf_snr_db", "Average SNR of the last completed over-the-air call", ["channel"], registry=self.registry)
        self.rx_gain = Gauge("mmdvm_multi_rx_gain_db", "SX1255 RX gain as applied", ["stage"], registry=self.registry)
        self.level_reference = Gauge("mmdvm_multi_level_reference_dbm", "dBm reading 0 dBFS at 0 dB RX gain", registry=self.registry)
        self.level_calibrated = Gauge("mmdvm_multi_level_calibrated", "1 if LevelReference was checked against a known signal", registry=self.registry)
        self.multi_up = Gauge("mmdvm_multi_up", "MMDVM-Multi systemd unit active", registry=self.registry)
        self.multi_channels = Gauge("mmdvm_multi_channels_configured", "Configured RF channel count", registry=self.registry)
        self.monitor_uptime = Gauge("mmdvm_monitor_uptime_seconds", "Monitor uptime", registry=self.registry)
        self.mqtt_broker_up = Gauge("mmdvm_mqtt_broker_up", "Monitor connected to MQTT", registry=self.registry)

    def _load_last_rf_calls(self) -> None:
        """Restore each channel's last over-the-air BER so a restart does not blank it."""
        rows = self.db.execute(
            "SELECT channel, ber, rssi, ended_at, source, snr FROM calls c WHERE direction = 'rx' AND ber IS NOT NULL "
            "AND ended_at = (SELECT MAX(ended_at) FROM calls WHERE channel = c.channel AND direction = 'rx' AND ber IS NOT NULL)"
        ).fetchall()
        for channel, ber, rssi, ended_at, source, snr in rows:
            state = self.channels.get(int(channel))
            if state is not None and state.has_ber:
                state.rf_ber, state.rf_at, state.rf_source = float(ber), float(ended_at), source or ""
                state.rf_rssi, state.rf_snr = number(rssi), number(snr)

    @staticmethod
    def _load_decoder(spec: str) -> Callable[[dict[str, Any]], dict[str, Any] | None]:
        module_name, separator, function_name = spec.partition(":")
        if not separator:
            raise ValueError(f"decoder must be module:function, got {spec!r}")
        return getattr(importlib.import_module(module_name), function_name)

    def decode(self, channel: int, payload: dict[str, Any]) -> dict[str, Any] | None:
        decoder = self.decoders.get(channel)
        return decoder(payload) if decoder else decode_host_json(payload)

    def ingest_levels(self, payload: dict[str, Any], now: float) -> None:
        """MMDVM-Multi's once-a-second per-channel power report."""
        report = payload.get("Levels")
        if not isinstance(report, dict):
            return
        transmitting = bool(report.get("tx"))
        with self.lock:
            self.multi_levels = {k: v for k, v in report.items() if k != "channels"}
            for item in report.get("channels", []):
                state = self.channels.get(int(item.get("channel", 0)))
                dbfs = number(item.get("avg_dbfs"))
                if state is None or dbfs is None:
                    continue
                dbm = number(item.get("avg_dbm"))
                offset = None if dbm is None else dbm - dbfs
                state.level_dbfs, state.level_dbm, state.level_at = dbfs, dbm, now
                sessions = [s for (ch, _), s in self.sessions.items() if ch == state.channel]
                receiving = [s for s in sessions if s.state == "rx"]
                # Only over-the-air reception raises the channel's input power; network
                # traffic (TX) is tracked through the "tx" flag instead.
                busy = bool(receiving) or state.state == "rx"
                samples = self.idle_levels[state.channel]
                if not busy:
                    samples.append((now, dbfs, transmitting))
                while samples and samples[0][0] < now - NOISE_WINDOW_SECONDS:
                    samples.popleft()
                floor = percentile([v for _, v, _ in samples], NOISE_PERCENTILE)
                quiet = percentile([v for _, v, tx in samples if not tx], NOISE_PERCENTILE)
                keyed = percentile([v for _, v, tx in samples if tx], NOISE_PERCENTILE)
                state.noise_floor_dbfs = floor
                to_dbm = (lambda v: None if v is None or offset is None else round(v + offset, 2))
                state.noise_floor_dbm, state.noise_floor_quiet_dbm, state.noise_floor_tx_dbm = to_dbm(floor), to_dbm(quiet), to_dbm(keyed)
                state.snr = None
                for session in receiving:
                    session.level_sum += db_to_power(dbfs)
                    session.level_count += 1
                    if dbm is not None:
                        session.rssi = state.rssi = session.rssi if state.rssi_from_host else dbm
                    if floor is not None:
                        state.snr = round(dbfs - floor, 2)

    def ingest(self, topic: str, raw: bytes) -> None:
        if topic == self.multi_topic:
            try:
                self.ingest_levels(json.loads(raw.decode("utf-8")), time.time())
            except Exception:
                LOG.exception("Invalid level report on %s", topic)
            return
        channel = self.topic_to_channel.get(topic)
        if channel is None:
            return
        try:
            payload = json.loads(raw.decode("utf-8"))
            event = self.decode(channel, payload)
        except Exception:
            LOG.exception("Invalid event on %s", topic)
            return
        if not event:
            return
        for key in ("rssi", "ber"):
            if key in event:
                event[key] = number(event[key])
        now = time.time()
        with self.lock:
            state = self.channels[channel]
            state.last_message = now
            kind = event.get("kind")
            slot = int(event.get("slot") or state.slot or 0)
            session = self.sessions.setdefault((channel, slot), SessionState(channel, slot))
            session.last_message = now
            if kind == "signal":
                if event.get("rssi") is not None:
                    state.rssi = session.rssi = event["rssi"]
                    state.rssi_from_host = True
                if event.get("ber") is not None:
                    state.ber = session.ber = event["ber"]
                state.slot = slot
            elif kind == "session":
                action = str(event.get("action", "update")).lower()
                if action in {"end", "stop", "lost", "idle"}:
                    self._finish_session(state, session, event, now, action)
                else:
                    origin = str(event.get("origin", "")).lower()
                    direction = "rx" if origin in {"rf", "radio"} else "tx" if origin in {"network", "net"} else "active"
                    if session.state == "idle":
                        session.rssi = session.ber = None
                        session.level_sum, session.level_count = 0.0, 0
                        state.rssi = state.ber = state.snr = None
                        state.rssi_from_host = False
                    session.state = state.state = direction
                    session.started_at = session.started_at or now
                    session.accounted_at = session.accounted_at or now
                    state.started_at = session.started_at
                    state.last_activity = now
                    session.origin = str(event.get("origin", session.origin))
                    session.source = str(event.get("source", session.source))
                    session.destination = str(event.get("destination", session.destination))
                    session.extra = dict(event.get("extra", session.extra))
                state.slot = slot
                state.origin = session.origin
                state.source = session.source
                state.destination = session.destination
                state.extra = session.extra
            elif kind == "state":
                value = str(event.get("state", "idle")).lower()
                direction = "rx" if value in {"kerchunk_rf", "relaying_rf", "relaying_wait_rf"} else "tx" if value in {"kerchunk_ext", "relaying_ext", "relaying_wait_ext"} else "idle"
                if direction == "idle" and session.state != "idle":
                    self._finish_session(state, session, event, now, value)
                elif direction != "idle":
                    if session.state == "idle":
                        session.rssi = session.ber = None
                        session.level_sum, session.level_count = 0.0, 0
                        state.rssi = state.ber = state.snr = None
                        state.rssi_from_host = False
                    session.state = state.state = direction
                    session.started_at = session.started_at or now
                    session.accounted_at = session.accounted_at or now
                    state.started_at = session.started_at
                state.last_activity = now

    @staticmethod
    def _destination_label(value: str) -> str:
        value = value.strip() or "unknown"
        return value[:48]

    def _traffic_label_values(self, state: ChannelState, session: SessionState) -> tuple[str, ...]:
        direction = session.state if session.state in {"rx", "tx"} else "unknown"
        return (str(state.channel), str(session.slot), direction, state.mode, state.network,
                self._destination_label(session.destination))

    def _account_session(self, state: ChannelState, session: SessionState, until: float) -> None:
        if session.state not in {"rx", "tx"} or session.accounted_at is None:
            return
        elapsed = max(0.0, until - session.accounted_at)
        if elapsed:
            self.traffic_seconds.labels(*self._traffic_label_values(state, session)).inc(elapsed)
            session.accounted_at = until

    def _finish_session(self, state: ChannelState, session: SessionState,
                        event: dict[str, Any], now: float, reason: str) -> None:
        if session.state not in {"rx", "tx", "active"}:
            return
        direction = session.state if session.state in {"rx", "tx"} else "unknown"
        self._account_session(state, session, now)
        labels = self._traffic_label_values(state, session)
        self.calls_total.labels(*labels).inc()
        self.last_call.labels(str(state.channel), str(session.slot), direction).set(now)
        duration = float(event.get("duration") or (now - session.started_at if session.started_at else 0.0))
        record = {
            "ended_at": now, "channel": state.channel, "slot": session.slot,
            "mode": state.mode, "network": state.network, "direction": direction,
            "source": session.source, "destination": session.destination,
            "duration": round(duration, 1),
            "rssi": event["rssi"] if event.get("rssi") is not None else session.rssi,
            "ber": event["ber"] if event.get("ber") is not None else session.ber,
            "reason": reason,
        }
        record["snr"] = None
        if direction == "rx" and session.level_count and state.noise_floor_dbfs is not None:
            average_dbfs = 10.0 * math.log10(session.level_sum / session.level_count)
            record["snr"] = round(average_dbfs - state.noise_floor_dbfs, 2)
            if not state.rssi_from_host and state.level_dbm is not None and state.level_dbfs is not None:
                record["rssi"] = round(average_dbfs + state.level_dbm - state.level_dbfs, 2)
        if direction == "rx" and state.has_ber and record["ber"] is not None:
            state.rf_ber, state.rf_rssi, state.rf_at = record["ber"], record["rssi"], now
            state.rf_source, state.rf_snr = session.source, record["snr"]
        self.calls.appendleft(record)
        self.db.execute(
            "INSERT INTO calls (ended_at,channel,slot,mode,network,direction,source,destination,"
            "duration,rssi,ber,reason,snr) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            tuple(record[key] for key in ("ended_at", "channel", "slot", "mode", "network",
                                          "direction", "source", "destination", "duration",
                                          "rssi", "ber", "reason", "snr")),
        )
        retention_days = int(self.config["monitor"].get("call_retention_days", 30))
        self.db.execute("DELETE FROM calls WHERE ended_at < ?", (now - retention_days * 86400,))
        self.db.commit()
        session.state = "idle"
        session.started_at = session.accounted_at = None
        session.rssi = session.ber = None
        session.level_sum, session.level_count = 0.0, 0
        state.state, state.started_at = "idle", None
        state.rssi = state.ber = state.snr = None
        state.rssi_from_host = False

    def refresh_health(self) -> None:
        def active(unit: str) -> bool:
            if not unit:
                return False
            try:
                return subprocess.run(
                    ["systemctl", "is-active", "--quiet", unit], timeout=2,
                    check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                ).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                return False
        with self.lock:
            for item in self.config["channels"]:
                state = self.channels[int(item["id"])]
                state.host_up = active(item.get("host_unit", "")) if state.enabled else False
                state.iq_up = active(item.get("iq_unit", "")) if state.enabled else False
                state.gateway_up = active(item.get("gateway_unit", "")) if state.enabled else False
            self._multi_is_up = active(self.config["monitor"].get("multi_unit", "mmdvm-multi.service"))

    def update_metrics(self) -> None:
        now = time.time()
        active_stale = float(self.config["monitor"].get("active_stale_seconds", 120))
        with self.lock:
            self.multi_up.set(float(getattr(self, "_multi_is_up", False)))
            self.multi_channels.set(sum(s.enabled for s in self.channels.values()))
            self.monitor_uptime.set(now - self.started_at)
            self.mqtt_broker_up.set(float(self.mqtt_connected))
            for stage in ("lna", "pga"):
                if number(self.multi_levels.get(f"{stage}_db")) is not None:
                    self.rx_gain.labels(stage).set(number(self.multi_levels[f"{stage}_db"]))
            if number(self.multi_levels.get("reference_dbm")) is not None:
                self.level_reference.set(number(self.multi_levels["reference_dbm"]))
                self.level_calibrated.set(float(bool(self.multi_levels.get("calibrated"))))
            for state in self.channels.values():
                ch = str(state.channel)
                self.configured.labels(ch, state.mode, state.network).set(float(state.enabled))
                self.host_up.labels(ch).set(float(state.host_up))
                self.iq_up.labels(ch).set(float(state.iq_up))
                self.gateway_up.labels(ch).set(float(state.gateway_up))
                path_up = self.mqtt_connected and state.host_up and state.enabled
                self.mqtt_up.labels(ch).set(float(path_up))
                if state.last_message:
                    self.mqtt_last_message.labels(ch).set(state.last_message)
                if state.last_activity:
                    self.last_activity.labels(ch).set(state.last_activity)
                level_stale = state.level_at is None or now - state.level_at > 10
                for gauge, value in ((self.level_dbfs, state.level_dbfs), (self.level_dbm, state.level_dbm),
                                     (self.noise_dbfs, state.noise_floor_dbfs), (self.noise_dbm, state.noise_floor_dbm),
                                     (self.noise_quiet_dbm, state.noise_floor_quiet_dbm),
                                     (self.noise_tx_dbm, state.noise_floor_tx_dbm), (self.snr, state.snr)):
                    if value is None or level_stale:
                        try:
                            gauge.remove(ch)
                        except KeyError:
                            pass
                    else:
                        gauge.labels(ch).set(value)
                if state.rf_snr is not None:
                    self.rf_snr.labels(ch).set(state.rf_snr)
                if state.rf_at is not None:
                    self.rf_ber.labels(ch).set(state.rf_ber)
                    self.rf_at.labels(ch).set(state.rf_at)
                    if state.rf_rssi is not None:
                        self.rf_rssi.labels(ch).set(state.rf_rssi)
            for (channel, slot_number), session in self.sessions.items():
                state = self.channels[channel]
                if session.state != "idle" and session.last_message and now - session.last_message > active_stale:
                    expires_at = session.last_message + active_stale
                    self._finish_session(state, session, {}, expires_at, "stale")
                self._account_session(state, session, now)
                ch, slot = str(channel), str(slot_number)
                self.rx.labels(ch, slot).set(float(session.state == "rx"))
                self.tx.labels(ch, slot).set(float(session.state == "tx"))
                self.duration.labels(ch, slot).set(now - session.started_at if session.started_at else 0)
                receiving = session.state == "rx"
                for gauge, value in ((self.rssi, session.rssi), (self.ber, session.ber)):
                    if receiving and value is not None:
                        gauge.labels(ch, slot).set(value)
                    else:
                        try:
                            gauge.remove(ch, slot)
                        except KeyError:
                            pass

    def state_document(self) -> dict[str, Any]:
        now = time.time()
        with self.lock:
            return {
                "generated_at": now, "mqtt_connected": self.mqtt_connected,
                "multi_up": bool(getattr(self, "_multi_is_up", False)),
                "levels": self.multi_levels,
                "channels": {str(k): v.public(now) for k, v in self.channels.items()},
                "sessions": {f"{ch}:{slot}": value.public(now) for (ch, slot), value in self.sessions.items()},
            }

    def calls_document(self) -> dict[str, Any]:
        with self.lock:
            rows = self.db.execute(
                "SELECT ended_at,channel,slot,mode,network,direction,source,destination,duration,rssi,ber,reason,snr "
                "FROM calls ORDER BY ended_at DESC LIMIT 500"
            ).fetchall()
            keys = ("ended_at", "channel", "slot", "mode", "network", "direction", "source",
                    "destination", "duration", "rssi", "ber", "reason", "snr")
            return {"calls": [dict(zip(keys, row)) for row in rows]}

    def destinations_document(self, seconds: int) -> dict[str, Any]:
        seconds = max(60, min(seconds, 30 * 86400))
        with self.lock:
            rows = self.db.execute(
                "SELECT destination,mode,network,direction,COUNT(*),SUM(duration) FROM calls "
                "WHERE ended_at >= ? AND destination <> '' GROUP BY destination,mode,network,direction "
                "ORDER BY SUM(duration) DESC LIMIT 50", (time.time() - seconds,)
            ).fetchall()
            return {"window_seconds": seconds, "destinations": [
                {"destination": row[0], "mode": row[1], "network": row[2], "direction": row[3],
                 "calls": row[4], "seconds": round(row[5], 1)} for row in rows
            ]}

    def system_document(self) -> dict[str, Any]:
        """Read lightweight Linux host counters without changing system state."""
        def read_text(path: str, default: str = "") -> str:
            try:
                return Path(path).read_text().strip()
            except OSError:
                return default

        mem = {}
        for line in read_text("/proc/meminfo").splitlines():
            key, _, value = line.partition(":")
            try:
                mem[key] = int(value.strip().split()[0]) * 1024
            except (ValueError, IndexError):
                pass
        cpu_parts = read_text("/proc/stat").splitlines()[0].split()
        cpu = [int(value) for value in cpu_parts[1:]] if cpu_parts[:1] == ["cpu"] else []
        net_rx = net_tx = 0
        for line in read_text("/proc/net/dev").splitlines()[2:]:
            _, separator, values = line.partition(":")
            if separator:
                fields = values.split()
                net_rx += int(fields[0])
                net_tx += int(fields[8])
        disk = os.statvfs("/")
        temp_raw = read_text("/sys/class/thermal/thermal_zone0/temp")
        try:
            temperature = round(float(temp_raw) / 1000.0, 1)
        except ValueError:
            temperature = None
        load = os.getloadavg()
        return {
            "generated_at": time.time(), "temperature_c": temperature,
            "uptime_seconds": float(read_text("/proc/uptime", "0").split()[0]),
            "load": [round(value, 2) for value in load],
            "memory_total_bytes": mem.get("MemTotal", 0),
            "memory_available_bytes": mem.get("MemAvailable", 0),
            "disk_total_bytes": disk.f_blocks * disk.f_frsize,
            "disk_available_bytes": disk.f_bavail * disk.f_frsize,
            "cpu_ticks": cpu, "network_rx_bytes": net_rx, "network_tx_bytes": net_tx,
        }


def number(value: Any) -> float | None:
    """A float from a JSON value; MMDVM-Host sends call RSSI as {"min","max","ave"}."""
    if isinstance(value, dict):
        value = value.get("ave")
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def decode_host_json(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize the common MMDVM-Host JSON objects without changing their source."""
    if "RSSI" in payload or "BER" in payload:
        rssi, ber = payload.get("RSSI", {}), payload.get("BER", {})
        base = rssi or ber
        return {"kind": "signal", "slot": base.get("slot", 0), "rssi": rssi.get("value"), "ber": ber.get("value")}
    for mode, body in payload.items():
        if not isinstance(body, dict):
            continue
        if mode.upper() == "FM" and "state" in body:
            return {"kind": "state", "state": body["state"]}
        if "action" in body:
            src = body.get("src_info", body.get("src_callsign", body.get("src", body.get("src_id", body.get("source_id", "")))))
            dst = body.get("dst_info", body.get("dst_callsign", body.get("dst", body.get("dst_id", ""))))
            return {"kind": "session", "action": body.get("action"), "slot": body.get("slot", 0),
                    "origin": body.get("source", body.get("origin", "")), "source": src,
                    "destination": dst, "duration": body.get("duration"), "rssi": body.get("rssi"),
                    "ber": body.get("ber"), "extra": {"mode": mode}}
    return None


def make_handler(monitor: Monitor):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            request_path = urlsplit(self.path).path
            if request_path == "/metrics":
                monitor.update_metrics()
                body, content_type = generate_latest(monitor.registry), CONTENT_TYPE_LATEST
            elif request_path == "/api/v1/state":
                body = json.dumps(monitor.state_document(), separators=(",", ":")).encode()
                content_type = "application/json; charset=utf-8"
            elif request_path == "/api/v1/calls":
                body = json.dumps(monitor.calls_document(), separators=(",", ":")).encode()
                content_type = "application/json; charset=utf-8"
            elif request_path == "/api/v1/system":
                body = json.dumps(monitor.system_document(), separators=(",", ":")).encode()
                content_type = "application/json; charset=utf-8"
            elif request_path == "/api/v1/destinations":
                try:
                    query = self.path.partition("?")[2]
                    seconds = int(next((part.split("=", 1)[1] for part in query.split("&") if part.startswith("seconds=")), "86400"))
                except (ValueError, IndexError):
                    seconds = 86400
                body = json.dumps(monitor.destinations_document(seconds), separators=(",", ":")).encode()
                content_type = "application/json; charset=utf-8"
            elif request_path == "/healthz":
                body, content_type = b"ok\n", "text/plain; charset=utf-8"
            else:
                web_root = Path(monitor.config["monitor"].get("web_root", "/opt/mmdvm-monitor/web"))
                relative = "index.html" if request_path in {"/", "/dashboard"} else request_path.lstrip("/")
                candidate = (web_root / relative).resolve()
                try:
                    candidate.relative_to(web_root.resolve())
                    body = candidate.read_bytes()
                except (OSError, ValueError):
                    self.send_error(404)
                    return
                content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, fmt, *args):
            LOG.debug(fmt, *args)
    return Handler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="/etc/mmdvm-monitor/channels.toml")
    args = parser.parse_args()
    with Path(args.config).open("rb") as handle:
        config = tomllib.load(handle)
    logging.basicConfig(level=getattr(logging, config["monitor"].get("log_level", "INFO").upper()),
                        format="%(asctime)s %(levelname)s %(message)s")
    monitor = Monitor(config)
    broker = config["mqtt"]
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=broker.get("client_id", "mmdvm-monitor"))
    if broker.get("username"):
        client.username_pw_set(broker["username"], broker.get("password"))
    def on_connect(client, userdata, flags, reason_code, properties):
        monitor.mqtt_connected = not reason_code.is_failure
        if monitor.mqtt_connected:
            for topic in [*monitor.topic_to_channel, monitor.multi_topic]:
                client.subscribe(topic, qos=int(broker.get("qos", 0)))
        else:
            LOG.error("MQTT connection failed: %s", reason_code)
    def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
        monitor.mqtt_connected = False
    client.on_connect, client.on_disconnect = on_connect, on_disconnect
    client.on_message = lambda client, userdata, message: monitor.ingest(message.topic, message.payload)
    client.connect_async(broker.get("host", "127.0.0.1"), int(broker.get("port", 1883)), int(broker.get("keepalive", 60)))
    client.loop_start()
    interval = float(config["monitor"].get("health_interval_seconds", 15))
    def health_loop():
        while True:
            monitor.refresh_health()
            time.sleep(interval)
    threading.Thread(target=health_loop, name="health", daemon=True).start()
    address = (config["monitor"].get("listen", "0.0.0.0"), int(config["monitor"].get("port", 9108)))
    LOG.info("Listening on http://%s:%d", *address)
    try:
        ThreadingHTTPServer(address, make_handler(monitor)).serve_forever()
    finally:
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
