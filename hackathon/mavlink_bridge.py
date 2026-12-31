"""MAVLink2 translator bridge for the SS-HD hackathon simulator.

This module is a *transport/framing adapter* only.  It never owns physics and
never creates a second simulator: every emitted value is read from the injected
``sim`` object via ``sim.telemetry(now)``, and every accepted command goes
through the single command path ``sim.apply_from(cmd, "MAVLINK_GCS")``.

Design constraints (see ``runs/mavlink_bridge_design_A3.md``):

* MAVLink2 ``common`` dialect (``pymavlink.dialects.v20.common``), STX 0xFD.
* Exactly one authoritative simulator; this bridge merely observes/forwards.
* No ``sim.step`` call, no state machine beyond transport/framing.
* Nothing is presented as hardware/GPS/airspeed/MSL-altitude/voltage/current.

Field conventions (documented so the GCS is not misled):

* ``HEARTBEAT.type`` = ``MAV_TYPE_VTOL_QUADROTOR`` (20): synthetic vehicle shape.
* ``HEARTBEAT.autopilot`` = ``MAV_AUTOPILOT_INVALID`` (8): there is no autopilot.
* ``HEARTBEAT.custom_mode`` local encoding:
  0=GROUND, 1=FLIGHT, 2=TRANSITION, 3=EMERGENCY_STOP, 4=RESET.
* ``ATTITUDE.yaw`` = ``Telemetry.heading`` in **radians** (MAVLink ATTITUDE.yaw
  is radians, [0, 2pi)); no rad->deg conversion.  ``roll``/``pitch`` and all
  body rates are synthetic 0.0 because the simulator has no such state.
* ``VFR_HUD.alt`` = simulated relative/AGL altitude - **not** MSL/barometric.
* ``VFR_HUD.airspeed``/``climb`` = synthetic 0.0 (no sensors); ``throttle`` is
  a synthetic fraction of mean motor RPM over ``HOVER_RPM`` (3200), not a real
  throttle output.  The four genuine RPMs are also emitted as NAMED_VALUE_FLOAT
  fields ``MOTOR1_RPM`` .. ``MOTOR4_RPM``.
* ``SYS_STATUS.voltage_battery`` = 65535 and ``current_battery`` = -1 mean
  "unknown" in MAVLink - no voltage/current is fabricated.
  ``battery_remaining`` is the simulator's honest percent (SIMULATED).
* ``GLOBAL_POSITION_INT`` and ``GPS_RAW_INT`` are never emitted: there is no
  geodetic origin and no GPS fix in ``hackathon/``.
* All human text is prefixed ``[SIM]`` and carries ``source_type=SIMULATED``.

The source label passed to ``sim.apply_from`` is the string ``"MAVLINK_GCS"``.
It is a log/ack label only - this module does not define or claim authority.
"""

from __future__ import annotations

import asyncio
import math
import socket
import time
from typing import Any, Optional

from pymavlink.dialects.v10 import all as mavlink1
from pymavlink.dialects.v20 import common as mavlink2

from .contracts import Ack, Command, CommandKind, Telemetry

__all__ = ["MavlinkBridge", "SOURCE_LABEL", "MAV_CMD_SSHD_EMERGENCY_STOP"]

#: Source label used only for logs/acks; not an authority claim.
SOURCE_LABEL = "MAVLINK_GCS"

#: Local, documented MAV_CMD for EMERGENCY_STOP (no standard equivalent that
#: is safe to reuse; DO_FLIGHTTERMINATION is deliberately *not* accepted).
#: Must fit MAV_CMD's uint16 wire field (424242 in the design doc is too large).
MAV_CMD_SSHD_EMERGENCY_STOP = 42042

_COMMAND_TTL_S = 3.0
_TELEMETRY_STALE_S = 3.0
_HOVER_RPM = 3200.0
_HEARTBEAT_PERIOD_S = 1.0
_RECV_BUFSIZE = 2048
_RECV_TIMEOUT_S = 0.01
_TICK_SLEEP_S = 0.01
_STATUSTEXT_MAX = 49  # MAVLink2 STATUSTEXT.text is char[50] (NUL terminated).

# Local -> MAV_CMD mapping for DO_SET_MODE.param1 (mirrors CUSTOM_MODE above).
_SET_MODE_PARAM_MAP = {
    0.0: CommandKind.GROUND_MODE,
    1.0: CommandKind.FLIGHT_MODE,
    3.0: CommandKind.EMERGENCY_STOP,
    4.0: CommandKind.RESET_SIMULATION,
}

_CUSTOM_MODE = {
    "GROUND": 0,
    "FLIGHT": 1,
    "TRANSITION": 2,
    "EMERGENCY_STOP": 3,
    "RESET": 4,
}


def _parse_endpoint(endpoint: str) -> tuple[str, int]:
    """Parse ``udpout:host:port`` / ``udpin:host:port`` / ``host:port``."""
    text = str(endpoint).strip()
    for prefix in ("udpout:", "udpin:", "udpout6:", "udpin6:", "udp:"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
            break
    host, sep, port_text = text.rpartition(":")
    if not sep:
        host, port_text = "127.0.0.1", text
    if not host:
        host = "127.0.0.1"
    return host, int(port_text)


def _mode_value(mode: Any) -> int:
    """Return the documented custom_mode integer for an OperatingMode."""
    name = getattr(mode, "value", mode)
    try:
        return _CUSTOM_MODE[str(name)]
    except KeyError:
        return 0


def _system_status(t: Telemetry) -> int:
    """Derive MAV_STATE from operating_mode + safety/link state (SIMULATED)."""
    mode = _mode_value(t.operating_mode)
    if mode == 3:  # EMERGENCY_STOP takes priority.
        return mavlink2.MAV_STATE_EMERGENCY
    degraded = (
        getattr(t.safety_state, "value", t.safety_state) != "OK"
        or getattr(t.connection_state, "value", t.connection_state)
        in ("LOST", "DISCONNECTED", "DEGRADED")
    )
    if degraded:
        return mavlink2.MAV_STATE_CRITICAL
    if mode == 4:  # RESET
        return mavlink2.MAV_STATE_UNINIT
    if mode == 1:  # FLIGHT
        return mavlink2.MAV_STATE_ACTIVE
    return mavlink2.MAV_STATE_STANDBY


def _statustext_bytes(text: str) -> bytes:
    """Encode text safely for a MAVLink2 STATUSTEXT field."""
    return text.encode("utf-8", "replace")[:_STATUSTEXT_MAX]


class MavlinkBridge:
    """Translate one injected simulator to/from MAVLink2 over UDP.

    The constructor signature is fixed by the A0 frozen interface.  Extra
    keyword arguments are intentionally *not* added; timing constants above
    are module-level so the interface cannot drift.
    """

    def __init__(
        self,
        sim: Any,
        *,
        out: str = "udpout:127.0.0.1:14550",
        in_: str = "udpin:127.0.0.1:14551",
        sysid: int = 1,
        compid: int = 1,
        hz: float = 10.0,
        ack_mirror: bool = False,
    ) -> None:
        self.sim = sim
        self.out = out
        self.in_ = in_
        self.sysid = int(sysid) & 0xFF
        self.compid = int(compid) & 0xFF
        self.hz = float(hz)
        # When True, command responses are also sent to the telemetry target
        # so an external GCS listening there can observe the ACK. Off by
        # default to keep unit-test transports isolated.
        self.ack_mirror = bool(ack_mirror)

        self._out_host, self._out_port = _parse_endpoint(out)
        self._in_host, self._in_port = _parse_endpoint(in_)
        self._out_target = (self._out_host, self._out_port)

        self._out_sock: Optional[socket.socket] = None
        self._in_sock: Optional[socket.socket] = None
        self._encoder: Optional[mavlink2.MAVLink] = None
        self._decoder: Optional[mavlink2.MAVLink] = None

        self._task: Optional[asyncio.Task] = None
        self._stop_flag = asyncio.Event()
        self._seq = 0  # monotonic command_id suffix; never reused.

    # -- lifecycle ---------------------------------------------------------

    def _open(self) -> None:
        if self._out_sock is not None:
            return
        # One bound socket for both directions: telemetry therefore originates
        # from <in_host>:<in_port>, so a GCS that replies to the source address
        # sends its commands back to the port this bridge actually listens on.
        self._in_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._in_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._in_sock.bind((self._in_host, self._in_port))
        self._in_sock.settimeout(_RECV_TIMEOUT_S)
        self._out_sock = self._in_sock
        # file=None: we pack frames ourselves so we can route ACKs back to the
        # command source instead of blindly using the telemetry target.
        self._encoder = mavlink2.MAVLink(None, srcSystem=self.sysid, srcComponent=self.compid)
        self._decoder = mavlink2.MAVLink(None)

    def _close(self) -> None:
        # _out_sock and _in_sock may be the same bound socket.
        for sock in {self._in_sock, self._out_sock}:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        self._in_sock = None
        self._out_sock = None
        self._encoder = None
        self._decoder = None

    async def start(self) -> None:
        """Start the translator loop (idempotent)."""
        if self._task is not None and not self._task.done():
            return
        self._open()
        self._stop_flag.clear()
        self._task = asyncio.create_task(self._run(), name="mavlink-bridge")

    async def stop(self) -> None:
        """Stop the loop and close sockets; no threads/processes are spawned."""
        self._stop_flag.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=1.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            except Exception:
                pass
        self._close()

    # -- low-level frame helpers ------------------------------------------

    def _pack(self, msg: mavlink2.MAVLink_message) -> bytes:
        """Pack a message into a MAVLink2 datagram, advancing the seq counter."""
        encoder = self._encoder or self._ensure_encoder()
        buf = bytes(msg.pack(encoder))
        encoder.seq = (encoder.seq + 1) % 256
        encoder.total_packets_sent += 1
        return buf

    def _send(self, frame: bytes, addr: Optional[tuple[str, int]] = None) -> None:
        if self._out_sock is None:
            return
        try:
            self._out_sock.sendto(frame, addr or self._out_target)
        except OSError:
            pass

    def _ensure_encoder(self) -> mavlink2.MAVLink:
        if self._encoder is None:
            self._encoder = mavlink2.MAVLink(
                None, srcSystem=self.sysid, srcComponent=self.compid
            )
        return self._encoder

    # -- outbound translation ---------------------------------------------

    def heartbeat_frame(self, t: Telemetry) -> bytes:
        """Build a HEARTBEAT frame from a telemetry snapshot."""
        m = self._ensure_encoder()
        base_mode = mavlink2.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED
        if t.armed_state:
            base_mode |= mavlink2.MAV_MODE_FLAG_SAFETY_ARMED
        msg = m.heartbeat_encode(
            mavlink2.MAV_TYPE_VTOL_QUADROTOR,
            mavlink2.MAV_AUTOPILOT_INVALID,
            int(base_mode),
            _mode_value(t.operating_mode),
            _system_status(t),
        )
        return self._pack(msg)

    def telemetry_frames(self, t: Telemetry, *, include_sys_status: bool = True) -> list[bytes]:
        """Build all telemetry datagrams from one simulator snapshot."""
        m = self._ensure_encoder()
        time_boot_ms = int(max(0.0, float(t.timestamp)) * 1000) & 0xFFFFFFFF
        frames: list[bytes] = []

        # ATTITUDE: yaw is already radians in Telemetry; roll/pitch/rates are
        # explicit synthetic zeros (the simulator has no attitude state).
        frames.append(
            self._pack(
                m.attitude_encode(
                    time_boot_ms,
                    0.0,  # roll  (SYNTHETIC)
                    0.0,  # pitch (SYNTHETIC)
                    float(t.heading),  # yaw, radians (REAL-SIM)
                    0.0, 0.0, 0.0,  # body rates (SYNTHETIC)
                )
            )
        )

        # VFR_HUD: honest ground speed/heading/AGL altitude; airspeed/climb
        # synthetic zero; throttle a clearly-synthetic RPM fraction.
        mean_rpm = sum(t.motor_rpms) / len(t.motor_rpms) if t.motor_rpms else 0.0
        throttle = int(max(0.0, min(100.0, round(100.0 * mean_rpm / _HOVER_RPM))))
        heading_deg = int(round(math.degrees(float(t.heading)) % 360.0)) % 360
        frames.append(
            self._pack(
                m.vfr_hud_encode(
                    0.0,  # airspeed (SYNTHETIC: no sensor)
                    float(t.ground_speed),
                    heading_deg,
                    throttle,  # SYNTHETIC RPM fraction, not real throttle
                    float(t.altitude),  # relative/AGL - NOT MSL
                    0.0,  # climb (SYNTHETIC: no vario in contract)
                )
            )
        )

        # Four genuine RPMs as named fields (no fabricated throttle/RPM claim).
        for i, rpm in enumerate(t.motor_rpms, start=1):
            frames.append(
                self._pack(
                    m.named_value_float_encode(
                        time_boot_ms, f"MOTOR{i}_RPM".encode("ascii"), float(rpm)
                    )
                )
            )

        # One startup caveat so synthetic values are never mistaken for sensors.
        frames.append(
            self.statustext_frame(
                "[SIM] source_type=SIMULATED; no GPS fix, no airspeed/MSL/voltage/current; "
                "yaw=heading(rad); alt=AGL; roll/pitch/throttle/climb synthetic",
                mavlink2.MAV_SEVERITY_INFO,
            )
        )

        if include_sys_status:
            frames.append(self.sys_status_frame(t))
        return frames

    def sys_status_frame(self, t: Telemetry) -> bytes:
        """SYS_STATUS: only battery percent is real; voltage/current = unknown."""
        m = self._ensure_encoder()
        return self._pack(
            m.sys_status_encode(
                0,  # onboard_control_sensors_present (0: none claimed)
                0,  # enabled
                0,  # health (no GPS lock implied)
                0,  # load
                65535,  # voltage_battery: UInt16 "unknown"
                -1,  # current_battery: int8 "unknown"
                int(max(0, min(100, round(float(t.battery))))),  # honest percent
                0, 0, 0, 0, 0, 0,  # drop/errors (no data)
            )
        )

    def statustext_frame(self, text: str, severity: int = mavlink2.MAV_SEVERITY_INFO) -> bytes:
        """Build a labelled STATUSTEXT frame."""
        m = self._ensure_encoder()
        return self._pack(m.statustext_encode(int(severity), _statustext_bytes(text)))

    def command_ack_frame(
        self,
        command: int,
        result: int,
        *,
        target_system: int = 0,
        target_component: int = 0,
    ) -> bytes:
        """Build a COMMAND_ACK echoing the inbound command id."""
        m = self._ensure_encoder()
        return self._pack(
            m.command_ack_encode(
                int(command),
                int(result),
                0,  # progress
                0,  # result_param2
                int(target_system) & 0xFF,
                int(target_component) & 0xFF,
            )
        )

    # -- inbound translation ----------------------------------------------

    def _command_to_kind(self, command: int, param1: float) -> Optional[CommandKind]:
        """Map an allow-listed MAV_CMD to a simulator CommandKind."""
        if command == mavlink2.MAV_CMD_COMPONENT_ARM_DISARM:
            if abs(float(param1) - 1.0) < 1e-6:
                return CommandKind.ARM
            if abs(float(param1) - 0.0) < 1e-6:
                return CommandKind.DISARM
            return None
        if command == mavlink2.MAV_CMD_DO_SET_MODE:
            for key, value in _SET_MODE_PARAM_MAP.items():
                if abs(float(param1) - key) < 1e-6:
                    return value
            return None
        if int(command) == MAV_CMD_SSHD_EMERGENCY_STOP:
            return CommandKind.EMERGENCY_STOP
        return None

    @staticmethod
    def _decode(raw: bytes) -> Optional[mavlink2.MAVLink_message]:
        # Decode either wire protocol. Mission Planner may send MAVLink1
        # (0xFE) commands until MAVLink2 negotiation completes, while this
        # bridge always emits MAVLink2 (0xFD). Both dialects share the
        # COMMAND_LONG fields consumed below.
        for module in (mavlink2, mavlink1):
            decoder = module.MAVLink(None)
            for offset in (0, 1):  # tolerate a stray leading byte from the socket
                msg = decoder.parse_char(bytes(raw[offset:]))
                if msg is not None:
                    return msg
        return None

    def handle_inbound(
        self, raw: bytes, addr: tuple[str, int]
    ) -> list[tuple[bytes, tuple[str, int]]]:
        """Process one inbound datagram.

        Returns a list of ``(frame, destination)`` pairs (COMMAND_ACK plus a
        STATUSTEXT reason).  Unsupported commands never reach ``sim.apply_from``.
        """
        responses: list[tuple[bytes, tuple[str, int]]] = []
        msg = self._decode(raw)
        if msg is None:
            return responses
        msg_type = msg.get_type()
        if msg_type not in ("COMMAND_LONG", "COMMAND_INT"):
            return responses

        command = int(getattr(msg, "command", 0))
        param1 = float(getattr(msg, "param1", 0.0))
        src_sys = int(msg.get_srcSystem())
        src_comp = int(msg.get_srcComponent())
        kind = self._command_to_kind(command, param1)

        def reply(result: int, text: str) -> None:
            ack_frame = self.command_ack_frame(
                command, result, target_system=src_sys, target_component=src_comp
            )
            status_frame = self.statustext_frame(
                text,
                mavlink2.MAV_SEVERITY_INFO
                if result == mavlink2.MAV_RESULT_ACCEPTED
                else mavlink2.MAV_SEVERITY_WARNING,
            )
            for frame in (ack_frame, status_frame):
                responses.append((frame, addr))
                if self.ack_mirror and self._out_target != addr:
                    responses.append((frame, self._out_target))

        if kind is None:
            reply(
                mavlink2.MAV_RESULT_UNSUPPORTED,
                "[SIM] unsupported MAV_CMD %d; only ARM/DISARM/GROUND_MODE/"
                "FLIGHT_MODE/EMERGENCY_STOP/RESET_SIMULATION are accepted" % command,
            )
            return responses

        self._seq += 1
        issued = time.time()
        cmd = Command(
            command_id=f"mavlink-{src_sys}-{src_comp}-{command}-{self._seq}",
            kind=kind,
            issued_at=issued,
            expires_at=issued + _COMMAND_TTL_S,
        )
        try:
            ack: Ack = self.sim.apply_from(cmd, SOURCE_LABEL)
        except Exception as exc:  # defensive: never let a bad sim kill the loop
            reply(mavlink2.MAV_RESULT_FAILED, f"[SIM] {kind.value} failed: {exc}")
            return responses

        accepted = bool(getattr(ack, "accepted", False))
        reason = str(getattr(ack, "reason", "") or "")
        result = mavlink2.MAV_RESULT_ACCEPTED if accepted else mavlink2.MAV_RESULT_DENIED
        verb = "ACCEPTED" if accepted else "DENIED"
        # Put the reason before the trailing label: STATUSTEXT is only 49
        # characters, so a long reason must not be truncated away.
        text = f"[SIM] {kind.value} {verb}: {reason} (SIMULATED)"
        reply(result, text)
        return responses

    # -- loop --------------------------------------------------------------

    def _drain_inbound(self) -> None:
        sock = self._in_sock
        if sock is None:
            return
        while True:
            try:
                raw, addr = sock.recvfrom(_RECV_BUFSIZE)
            except socket.timeout:
                return
            except OSError:
                return
            for frame, dest in self.handle_inbound(raw, addr):
                self._send(frame, dest)

    def _forward_events(self) -> None:
        drain = getattr(self.sim, "drain_events", None)
        if not callable(drain):
            return
        try:
            events = drain() or []
        except Exception:
            return
        for event in events[:20]:  # bounded per tick
            detail = str(getattr(event, "detail", ""))[:40]
            kind = str(getattr(event, "kind", "event"))[:16]
            self._send(
                self.statustext_frame(
                    f"[SIM] {kind}: {detail}", mavlink2.MAV_SEVERITY_INFO
                )
            )

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        period = 1.0 / max(self.hz, 0.1)
        next_telemetry = loop.time()
        next_heartbeat = loop.time()
        last_t: Optional[Telemetry] = None
        while not self._stop_flag.is_set():
            try:
                self._drain_inbound()
                now = loop.time()
                t: Optional[Telemetry] = None
                if now >= next_telemetry:
                    request_now = time.time()
                    try:
                        t = self.sim.telemetry(request_now)
                    except Exception:
                        t = None
                    if t is not None:
                        last_t = t
                        timestamp = float(t.timestamp)
                        # Only epoch-like timestamps are comparable to wall
                        # clock.  A sim-local monotonic clock (as used by the
                        # demo server) is owned by the sim, so do not falsely
                        # declare it stale.
                        age = request_now - timestamp if timestamp > 1e6 else 0.0
                        if age <= _TELEMETRY_STALE_S:
                            for frame in self.telemetry_frames(t):
                                self._send(frame)
                        else:
                            self._send(
                                self.statustext_frame(
                                    "[SIM] telemetry stale; values withheld",
                                    mavlink2.MAV_SEVERITY_WARNING,
                                )
                            )
                    next_telemetry = now + period
                if now >= next_heartbeat:
                    hb_t = t or last_t
                    if hb_t is not None:
                        self._send(self.heartbeat_frame(hb_t))
                    next_heartbeat = now + _HEARTBEAT_PERIOD_S
                self._forward_events()
                await asyncio.sleep(_TICK_SLEEP_S)
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(0.05)
