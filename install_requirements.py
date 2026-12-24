"""
install_requirements.py
-----------------------
Инсталира пакетите от requirements.txt за ТОЗИ Python (същия, с който се
пуска ботът). Удобно, ако пускаш скриптовете с бутона Run във VS Code.

Пусни: python install_requirements.py
(същото като: python -m pip install -r requirements.txt)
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
