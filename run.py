"""Starts the development server:  python run.py   (or ./start.sh, which also prepares MongoDB)."""
import os
import sys

from app import create_app, DatabaseUnavailable

if __name__ == "__main__":
    try:
        app = create_app()
    except DatabaseUnavailable as error:
        print("ERROR: %s" % error)
        sys.exit(1)
    # update 178: load the speech-to-text and photo models in the background, so the first recording / photo is quick
    from app.models import stt, ocr_local
    stt.preload()
    ocr_local.warm_up()
    app.run(host=os.environ.get("AOI_HOST", "127.0.0.1"), port=int(os.environ.get("AOI_PORT", "5000")),
            debug=os.environ.get("AOI_DEBUG", "0") == "1")
