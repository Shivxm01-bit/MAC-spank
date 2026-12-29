cat << 'EOF' > README.md
# MacSpank

A macOS utility built with Python that detects taps/impacts and plays reactive audio cues.

## Project Structure
- `main.py` — Main entry point for the application
- `Detector/` — Tap/impact detection logic and sound assets
- `Charge/` — Charging state monitoring and audio chimes
- `main.spec` — PyInstaller build configuration

## Setup & Usage
1. Activate your virtual environment:
   ```bash
   source .venv/bin/activate
   ```
2. Run the application:
   ```bash
   python main.py
   ```
EOF
