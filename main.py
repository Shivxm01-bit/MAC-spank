import subprocess
import os
import sys

# Get the directory of the current script to avoid pathing errors
base_dir = os.path.dirname(os.path.abspath(__file__))

detector_path = os.path.join(base_dir, "Detector", "tap_reactor.py")
charger_path = os.path.join(base_dir, "Charge", "charger_chime.py")

print("💥 Launching MacSpank Unified Suite...")

# Start both background features seamlessly
detector_proc = subprocess.Popen([sys.executable, detector_path])
charger_proc = subprocess.Popen([sys.executable, charger_path])

try:
    # Keep the main process alive while background workers run
    detector_proc.wait()
    charger_proc.wait()
except KeyboardInterrupt:
    print("\n🛑 Shutting down MacSpank systems...")
    detector_proc.terminate()
    charger_proc.terminate()