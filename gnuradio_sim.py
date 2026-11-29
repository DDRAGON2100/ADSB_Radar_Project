import math
import os
import random
import re
import threading
import time
from adsb_decoder import CRC_POLY, REF_LAT, REF_LON

CHARSET = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ#####_###############0123456789######"


def _append_crc24(payload_22_hex: str) -> str:
    msg_bytes = bytes.fromhex(payload_22_hex)
    crc = 0
    for byte in msg_bytes:
        crc ^= byte << 16
        for _ in range(8):
            if crc & 0x800000:
                crc = ((crc << 1) ^ CRC_POLY) & 0xFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFF
    return payload_22_hex + f"{crc:06X}"


def encode_callsign_frame(icao_hex: str, callsign: str) -> str:
    cs = callsign.upper().ljust(8)[:8]
    bits = "10001" + "101" + bin(int(icao_hex, 16))[2:].zfill(24)
    me = "00100" + "000"
    for ch in cs:
        idx = CHARSET.find(ch)
        if idx < 0:
            idx = 32
        me += bin(idx)[2:].zfill(6)
    payload_hex = f"{int(bits + me, 2):022X}"
    return _append_crc24(payload_hex)


def encode_position_frame(icao_hex: str, lat: float, lon: float, alt_ft: int, odd: int = 0) -> str:
    bits = "10001" + "101" + bin(int(icao_hex, 16))[2:].zfill(24)
    n_alt = max(0, min(4095, int((alt_ft + 1000) / 25)))
    n_bin = bin(n_alt)[2:].zfill(11)
    alt_12 = n_bin[:7] + "1" + n_bin[7:]

    nz = 15.0
    dlat = 360.0 / (4.0 * nz - odd)
    yz = math.floor(131072.0 * ((lat % dlat) / dlat) + 0.5) & 0x1FFFF

    nl = 50 if odd else 51
    dlon = 360.0 / nl
    xz = math.floor(131072.0 * ((lon % dlon) / dlon) + 0.5) & 0x1FFFF

    me = "01011" + "00" + "0" + alt_12 + "0" + str(odd) + bin(yz)[2:].zfill(17) + bin(xz)[2:].zfill(17)
    payload_hex = f"{int(bits + me, 2):022X}"
    return _append_crc24(payload_hex)


class GNURadioADSBSimulator:
    def __init__(self, decoder, hex_file: str = "delhi_1h.hex.txt"):
        self.decoder = decoder
        base_dir = os.path.dirname(os.path.abspath(__file__))
        self.hex_file = os.path.join(base_dir, hex_file)
        self.running = False
        self._thread = None
        self.tick_count = 0

        self.ghost_active = False
        self.rffi_spoof_ticks = 0
        self.tdoa_spoof_ticks = 0
        self.ind_cgru_enabled = True
        self.corridor_only_view = True

        self.replay_frames = self._load_hex_sample(limit=3000)

        self.fleet = [
            {"icao": "80A118", "callsign": "IGO619",  "squawk": "4410", "lat": 28.73, "lon": 77.52, "alt": 35277, "spd": 440, "hdg": 144},
            {"icao": "80A4A1", "callsign": "AIC402",  "squawk": "2145", "lat": 28.22, "lon": 76.85, "alt": 29780, "spd": 482, "hdg": 345},
            {"icao": "80A9C3", "callsign": "VTI881",  "squawk": "5312", "lat": 28.78, "lon": 77.38, "alt": 28424, "spd": 510, "hdg": 214},
            {"icao": "80A615", "callsign": "IGO502P", "squawk": "3104", "lat": 28.92, "lon": 76.72, "alt": 31000, "spd": 455, "hdg": 135},
            {"icao": "80A810", "callsign": "AIC2376", "squawk": "6221", "lat": 28.28, "lon": 76.74, "alt": 34000, "spd": 470, "hdg": 52},
            {"icao": "80A733", "callsign": "SEJ710",  "squawk": "1470", "lat": 28.88, "lon": 77.22, "alt": 24500, "spd": 420, "hdg": 205},
            {"icao": "80A3FC", "callsign": "AKJ142",  "squawk": "4055", "lat": 28.62, "lon": 76.58, "alt": 18200, "spd": 385, "hdg": 95},
            {"icao": "80A3CC", "callsign": "AXB419",  "squawk": "2731", "lat": 28.16, "lon": 77.32, "alt": 33000, "spd": 460, "hdg": 335},
            {"icao": "80ABFA", "callsign": "SDG186",  "squawk": "1124", "lat": 28.34, "lon": 76.96, "alt": 12400, "spd": 310, "hdg": 32},
            {"icao": "80A59D", "callsign": "LLR874",  "squawk": "3516", "lat": 28.82, "lon": 77.08, "alt": 10800, "spd": 290, "hdg": 188},
        ]
        self._seed_initial_routes()

    def _seed_initial_routes(self):
        for ac in self.fleet:
            cs_frame = encode_callsign_frame(ac["icao"], ac["callsign"])
            self.decoder.process_frame(
                cs_frame,
                meta={"callsign": ac["callsign"], "is_simulated_corridor": True, "source": "GNURADIO-1090ES"},
            )
            rad = math.radians(ac["hdg"])
            for step in range(14, 0, -1):
                back_deg = (ac["spd"] * (step * 18.0 / 3600.0)) / 60.0
                lat_p = ac["lat"] - back_deg * math.cos(rad)
                lon_p = ac["lon"] - (back_deg * math.sin(rad)) / max(math.cos(math.radians(ac["lat"])), 0.2)
                pos_f = encode_position_frame(ac["icao"], lat_p, lon_p, ac["alt"], odd=step % 2)
                self.decoder.process_frame(
                    pos_f,
                    meta={
                        "callsign": ac["callsign"],
                        "squawk": ac["squawk"],
                        "altitude_ft": ac["alt"],
                        "speed_kt": ac["spd"],
                        "heading_deg": ac["hdg"],
                        "rssi_dbm": -63.0,
                        "snr_db": 24.5,
                        "cfo_hz": 92.0,
                        "cpo_deg": 1.2,
                        "rffi_confidence": 97.4,
                        "tdoa_residual_ns": 12.0,
                        "is_simulated_corridor": True,
                        "source": "GNURADIO-1090ES",
                    },
                )

    def _load_hex_sample(self, limit: int = 3000):
        frames = []
        if not os.path.exists(self.hex_file):
            return frames
        pat = re.compile(r"\*?([0-9A-Fa-f]{28});?")
        try:
            with open(self.hex_file, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    m = pat.search(line)
                    if m:
                        frames.append(m.group(1).upper())
                        if len(frames) >= limit:
                            break
        except Exception:
            pass
        return frames

    def trigger_ghost_attack(self, enable: bool = True):
        self.ghost_active = enable
        if not enable and "8990FF" in self.decoder.tracks:
            self.decoder.tracks.pop("8990FF", None)

    def trigger_rffi_spoof(self):
        self.rffi_spoof_ticks = 10

    def trigger_tdoa_spoof(self):
        self.tdoa_spoof_ticks = 10

    def toggle_ind_cgru(self):
        self.ind_cgru_enabled = not self.ind_cgru_enabled
        return self.ind_cgru_enabled

    def toggle_traffic_view(self):
        self.corridor_only_view = not self.corridor_only_view
        return self.corridor_only_view

    def reset_simulation(self):
        self.ghost_active = False
        self.rffi_spoof_ticks = 0
        self.tdoa_spoof_ticks = 0
        self.decoder.clear()
        self._seed_initial_routes()

    def start(self):
        if self.running:
            return
        self.running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def _step_aircraft(self, ac: dict, dt_sec: float = 1.0):
        dist_deg = (ac["spd"] * (dt_sec * 4.0 / 3600.0)) / 60.0
        rad = math.radians(ac["hdg"])
        ac["lat"] += dist_deg * math.cos(rad)
        ac["lon"] += (dist_deg * math.sin(rad)) / max(math.cos(math.radians(ac["lat"])), 0.2)
        ac["hdg"] = (ac["hdg"] + random.uniform(-0.6, 0.6)) % 360.0

        if abs(ac["lat"] - REF_LAT) > 0.72 or abs(ac["lon"] - REF_LON) > 0.82:
            ac["hdg"] = (ac["hdg"] + 150.0) % 360.0

    def _run_loop(self):
        replay_idx = 0
        while self.running:
            self.tick_count += 1
            odd_flag = self.tick_count % 2

            # 1. Decode authentic Delhi 1h hex dataset in background
            if self.replay_frames:
                batch = 6 if self.ind_cgru_enabled else 3
                for _ in range(batch):
                    raw_hex = self.replay_frames[replay_idx % len(self.replay_frames)]
                    replay_idx += 1
                    self.decoder.process_frame(
                        raw_hex,
                        meta={
                            "rssi_dbm": random.uniform(-76.0, -58.0),
                            "snr_db": random.uniform(18.5, 29.0),
                            "cfo_hz": random.uniform(55.0, 240.0),
                            "cpo_deg": random.uniform(0.6, 1.9),
                            "rffi_confidence": random.uniform(91.0, 98.5),
                            "tdoa_residual_ns": random.uniform(8.0, 32.0),
                            "overlap_separated": self.ind_cgru_enabled and (replay_idx % 4 == 0),
                            "is_simulated_corridor": False,
                            "source": "DELHI-1H-HEX",
                        },
                    )

            # 2. Stream 10 color-coded airline corridors
            for ac in self.fleet:
                self._step_aircraft(ac, 1.0)
                if self.tick_count % 5 == 1:
                    cs_frame = encode_callsign_frame(ac["icao"], ac["callsign"])
                    self.decoder.process_frame(
                        cs_frame,
                        meta={"callsign": ac["callsign"], "is_simulated_corridor": True, "source": "GNURADIO-1090ES"},
                    )

                is_rffi = (ac["callsign"] == "VTI881" and self.rffi_spoof_ticks > 0)
                is_tdoa = (ac["callsign"] == "AIC402" and self.tdoa_spoof_ticks > 0)
                is_spoof = is_rffi or is_tdoa

                diag_detail = ""
                attack_type = None
                if is_rffi:
                    attack_type = "RFFI_DRIFT"
                    diag_detail = (
                        "SPOOF DETECTED (Zheng et al. RFFI Method): VTI881's RF oscillator carrier offset jumped to 2840 Hz "
                        "(normal < 300 Hz), proving an unauthorized SDR transmitter is impersonating Vistara VTI881."
                    )
                elif is_tdoa:
                    attack_type = "TDOA_REPLAY"
                    diag_detail = (
                        "SPOOF DETECTED (Bagarić et al. TDoA Method): AIC402's 3-receiver Time Difference of Arrival residual "
                        "is 640 ns (192m position mismatch), confirming a ground-based ADS-B replay attack."
                    )

                pos_frame = encode_position_frame(ac["icao"], ac["lat"], ac["lon"], ac["alt"], odd=odd_flag)
                self.decoder.process_frame(
                    pos_frame,
                    meta={
                        "callsign": ac["callsign"],
                        "squawk": ac["squawk"],
                        "altitude_ft": ac["alt"],
                        "speed_kt": ac["spd"],
                        "heading_deg": ac["hdg"],
                        "rssi_dbm": -21.0 if is_spoof else random.uniform(-71.0, -54.0),
                        "snr_db": 36.2 if is_spoof else random.uniform(20.0, 33.0),
                        "cfo_hz": 2840.0 if is_rffi else random.uniform(70.0, 195.0),
                        "cpo_deg": 14.8 if is_rffi else random.uniform(0.7, 1.8),
                        "rffi_confidence": 28.4 if is_rffi else random.uniform(93.5, 99.1),
                        "tdoa_residual_ns": 640.0 if is_tdoa else random.uniform(9.0, 28.0),
                        "injected_spoof": is_spoof,
                        "attack_type": attack_type,
                        "diagnostic_detail": diag_detail,
                        "is_simulated_corridor": True,
                        "source": "GNURADIO-1090ES",
                    },
                )

            if self.rffi_spoof_ticks > 0:
                self.rffi_spoof_ticks -= 1
            if self.tdoa_spoof_ticks > 0:
                self.tdoa_spoof_ticks -= 1

            # 3. Rogue Ghost Aircraft Injection (GHOST9 / 8990FF)
            if self.ghost_active:
                ghost_lat = REF_LAT + 0.10 * math.sin(self.tick_count * 0.25)
                ghost_lon = REF_LON + 0.10 * math.cos(self.tick_count * 0.25)
                g_cs = encode_callsign_frame("8990FF", "GHOST9")
                g_pos = encode_position_frame("8990FF", ghost_lat, ghost_lon, 26400, odd=odd_flag)
                self.decoder.process_frame(
                    g_cs,
                    meta={"callsign": "GHOST9", "is_simulated_corridor": True, "source": "SDR-ROGUE-TX"},
                )
                self.decoder.process_frame(
                    g_pos,
                    meta={
                        "callsign": "GHOST9",
                        "squawk": "7700",
                        "altitude_ft": 26400,
                        "speed_kt": 650,
                        "heading_deg": (self.tick_count * 18) % 360,
                        "rssi_dbm": -14.0,
                        "snr_db": 38.5,
                        "cfo_hz": 3420.0,
                        "cpo_deg": 22.4,
                        "rffi_confidence": 14.2,
                        "tdoa_residual_ns": 890.0,
                        "injected_spoof": True,
                        "attack_type": "GHOST_INJECTION",
                        "diagnostic_detail": (
                            "ROGUE GHOST AIRCRAFT (GHOST9 / 8990FF): Unregistered ICAO hex injecting fake circular orbit over Delhi. "
                            "Failed RFFI hardware check (14.2%), TDoA multilateration (890 ns), and RSSI power threshold (-14.0 dBm)."
                        ),
                        "is_simulated_corridor": True,
                        "source": "SDR-ROGUE-TX",
                    },
                )

            time.sleep(1.0)