import os
from flask import Flask, jsonify, render_template, request
from adsb_decoder import ADSBDecoderEngine, REF_LAT, REF_LON
from gnuradio_sim import GNURadioADSBSimulator

app = Flask(__name__)

decoder = ADSBDecoderEngine(ref_lat=REF_LAT, ref_lon=REF_LON)
simulator = GNURadioADSBSimulator(decoder=decoder, hex_file="delhi_1h.hex.txt")
simulator.start()


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/radar", methods=["GET"])
def api_radar():
    data = decoder.snapshot(max_age_sec=90.0, corridor_only=simulator.corridor_only_view)
    data["sim_state"] = {
        "ghost_active": simulator.ghost_active,
        "rffi_spoof_ticks": simulator.rffi_spoof_ticks,
        "tdoa_spoof_ticks": simulator.tdoa_spoof_ticks,
        "ind_cgru_enabled": simulator.ind_cgru_enabled,
        "corridor_only_view": simulator.corridor_only_view,
        "dataset_loaded": len(simulator.replay_frames) > 0,
        "dataset_frames": len(simulator.replay_frames),
    }
    return jsonify(data)


@app.route("/api/config", methods=["POST"])
def api_config():
    body = request.get_json(silent=True) or {}
    lat = body.get("lat", REF_LAT)
    lon = body.get("lon", REF_LON)
    decoder.update_reference(float(lat), float(lon))
    return jsonify({"status": "ok", "lat": decoder.ref_lat, "lon": decoder.ref_lon})


@app.route("/api/spoof/ghost", methods=["POST"])
def api_spoof_ghost():
    body = request.get_json(silent=True) or {}
    enable = bool(body.get("enable", not simulator.ghost_active))
    simulator.trigger_ghost_attack(enable)
    return jsonify({"status": "ok", "ghost_active": simulator.ghost_active})


@app.route("/api/spoof/rffi", methods=["POST"])
def api_spoof_rffi():
    simulator.trigger_rffi_spoof()
    return jsonify({"status": "ok", "rffi_spoof_ticks": simulator.rffi_spoof_ticks})


@app.route("/api/spoof/tdoa", methods=["POST"])
def api_spoof_tdoa():
    simulator.trigger_tdoa_spoof()
    return jsonify({"status": "ok", "tdoa_spoof_ticks": simulator.tdoa_spoof_ticks})


@app.route("/api/dsp/cgru", methods=["POST"])
def api_dsp_cgru():
    state = simulator.toggle_ind_cgru()
    return jsonify({"status": "ok", "ind_cgru_enabled": state})


@app.route("/api/view/toggle", methods=["POST"])
def api_view_toggle():
    state = simulator.toggle_traffic_view()
    return jsonify({"status": "ok", "corridor_only_view": state})


@app.route("/api/clear", methods=["POST"])
def api_clear():
    simulator.reset_simulation()
    return jsonify({"status": "cleared"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)