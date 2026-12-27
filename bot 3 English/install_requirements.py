"""
install_requirements.py
-----------------------
Installs the packages from requirements.txt for THIS Python (the same one that
runs the bot). Handy if you start the scripts with the Run button in VS Code.

Run: python install_requirements.py
(the same as: python -m pip install -r requirements.txt)
"""

import os
import subprocess
import sys

REQUIREMENTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "requirements.txt")


def main():
    print(f"Python: {sys.executable} ({sys.version.split()[0]})")
    cmd = [sys.executable, "-m", "pip", "install", "-r", REQUIREMENTS]
    print("Пускам:", " ".join(cmd), flush=True)
    code = subprocess.call(cmd)
    if code == 0:
        print("\nГотово: пакетите са инсталирани. Следваща стъпка: python train_model.py")
    else:
        print(f"\npip завърши с грешка (код {code}) - виж съобщението по-горе.")
    sys.exit(code)


if __name__ == "__main__":
    main()
