"""
Local web dashboard for PlayItNews post management.
Run:  python webapp.py
Open: http://localhost:5003

The Flask app is assembled in ``web/`` (blueprints) on top of ``services/``.
"""
import logging
import os
import socket

from web import create_app

PORT = 5003

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-5s  %(name)-12s  %(message)s",
    datefmt="%d.%m %H:%M:%S",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("playitnews.log", encoding="utf-8"),
    ],
)
logging.getLogger("werkzeug").setLevel(logging.ERROR)

app = create_app()


if __name__ == "__main__":
    os.makedirs("static", exist_ok=True)
    local_ip = socket.gethostbyname(socket.gethostname())
    print("=" * 50)
    print("  PlayItNews Dashboard")
    print(f"  Local:   http://localhost:{PORT}")
    print(f"  Network: http://{local_ip}:{PORT}")
    print("=" * 50)
    app.run(host="0.0.0.0", port=PORT, debug=False, threaded=True)
