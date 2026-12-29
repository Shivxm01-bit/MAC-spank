import psutil
import time
import os

AUDIO_FILE = "charge_sound.mp3"
CHECK_INTERVAL = 0.2  # Time in seconds between power grid checks

def monitor_charger():
    print("⚡ Charger Chime utility initialized successfully.")
    
    # Establish baseline state on startup
    battery = psutil.sensors_battery()
    if battery is None:
        print("❌ Error: Could not read system power architecture.")
        return
        
    last_plugged_state = battery.power_plugged
    print(f"🔋 Current Power State: {'Connected to Wall Outlet' if last_plugged_state else 'Running on Internal Battery'}")
    print("👀 Monitoring charging port connections... Press Ctrl+C to stop.\n")

    while True:
        try:
            battery = psutil.sensors_battery()
            if battery is not None:
                current_plugged_state = battery.power_plugged
                
                # Check for the exact millisecond the state flips from Unplugged -> Plugged
                if current_plugged_state and not last_plugged_state:
                    print("🔌 Charger Connected! Triggering custom audio alert...")
                    os.system(f"afplay {AUDIO_FILE} &")
                
                elif not current_plugged_state and last_plugged_state:
                    print("🔋 Power Adapter Disconnected. Switched to internal cells.")
                
                # Update tracker baseline for next loop iteration
                last_plugged_state = current_plugged_state
                
            time.sleep(CHECK_INTERVAL)
            
        except KeyboardInterrupt:
            print("\n👋 Disarming Charger Chime utility. Goodbye!")
            break
        except Exception as e:
            print(f"Error checking power metrics: {e}")
            time.sleep(2)

if __name__ == "__main__":
    monitor_charger()