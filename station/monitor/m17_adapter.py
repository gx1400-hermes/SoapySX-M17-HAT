"""Example M17 decoder plug-in. Replace or extend for the deployed M17 publisher."""

from typing import Any


def decode(payload: dict[str, Any]) -> dict[str, Any] | None:
    if "RSSI" in payload or "BER" in payload:
        rssi, ber = payload.get("RSSI", {}), payload.get("BER", {})
        return {"kind": "signal", "slot": 0, "rssi": rssi.get("value"), "ber": ber.get("value")}
    event = payload.get("M17", payload)
    if not isinstance(event, dict):
        return None
    if "action" in event:
        return {"kind": "session", "action": event["action"], "slot": 0,
                "origin": event.get("origin", event.get("source_type", event.get("source", ""))),
                "source": event.get("src_callsign", event.get("callsign", event.get("source", ""))),
                "destination": event.get("dst_callsign", event.get("reflector", event.get("destination", ""))),
                "duration": event.get("duration"), "rssi": event.get("rssi"), "ber": event.get("ber"),
                "extra": {k: v for k, v in event.items() if k not in {"action", "origin", "source_type", "callsign", "source", "reflector", "destination"}}}
    if "rssi" in event or "ber" in event:
        return {"kind": "signal", "slot": 0, "rssi": event.get("rssi"), "ber": event.get("ber")}
    if "state" in event:
        return {"kind": "state", "state": event["state"]}
    return None
