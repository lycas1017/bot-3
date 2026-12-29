"""
refresh_page.py
---------------
28 Dec: restarts only the page server (the phone app and the 3D city), so that it shows its new code. An open page
reloads by itself. The trading bot keeps running: nothing here touches it.
"""

import sys

import phone_app

if __name__ == "__main__":
    if not phone_app.stop_panel():
        sys.exit(1)
    phone_app.launch_panel()
