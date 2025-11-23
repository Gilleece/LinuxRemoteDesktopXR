import subprocess
import re
import logging

logger = logging.getLogger(__name__)

class DisplayManager:
    def __init__(self, resolution_strategy="resize_display"):
        self.original_mode = None
        self.output_name = None
        self.created_mode_name = None
        self.resolution_strategy = resolution_strategy

    def get_connected_output(self):
        try:
            output = subprocess.check_output(["xrandr"]).decode("utf-8")
            # Look for "connected" line
            # eDP-1 connected 1536x1024+0+0 ...
            match = re.search(r"^(\S+) connected (?:primary )?(\d+x\d+)", output, re.MULTILINE)
            if match:
                return match.group(1), match.group(2)
            # Fallback if no resolution set yet (maybe?)
            match = re.search(r"^(\S+) connected", output, re.MULTILINE)
            if match:
                return match.group(1), None
        except Exception as e:
            logger.error(f"Error getting connected output: {e}")
        return None, None

    def create_and_set_mode(self, width, height, refresh_rate=60):
        if self.resolution_strategy != "resize_display":
            logger.info(f"Resolution strategy is '{self.resolution_strategy}', skipping physical display resize.")
            return True

        output_name, current_mode = self.get_connected_output()
        if not output_name:
            logger.error("No connected output found")
            return False
        
        self.output_name = output_name
        if not self.original_mode:
            self.original_mode = current_mode
            logger.info(f"Saved original mode: {self.original_mode} for {self.output_name}")

        mode_name = f"{width}x{height}_LRDXR"
        self.created_mode_name = mode_name

        try:
            # 1. Generate modeline using cvt
            cvt_out = subprocess.check_output(["cvt", str(width), str(height), str(refresh_rate)]).decode("utf-8")
            # Example output: "Modeline \"1920x1080_60.00\"  173.00  1920 2048 2248 2576  1080 1083 1088 1120 -hsync +vsync"
            modeline = re.search(r"Modeline\s+\".*?\"\s+(.*)", cvt_out).group(1)
            
            # 2. Create new mode
            logger.info(f"Creating new mode: {mode_name} with params {modeline}")
            try:
                subprocess.check_call(["xrandr", "--newmode", mode_name] + modeline.split())
            except subprocess.CalledProcessError:
                logger.warning(f"Mode {mode_name} might already exist, continuing...")

            # 3. Add mode to output
            logger.info(f"Adding mode {mode_name} to {output_name}")
            subprocess.check_call(["xrandr", "--addmode", output_name, mode_name])

            # 4. Set mode
            logger.info(f"Setting mode {mode_name} on {output_name}")
            subprocess.check_call(["xrandr", "--output", output_name, "--mode", mode_name])
            
            return True

        except Exception as e:
            logger.error(f"Failed to set resolution via newmode: {e}")
            # Fallback to scale-from if newmode fails (e.g. hardware limit)
            try:
                logger.info("Falling back to scale-from...")
                subprocess.check_call([
                    "xrandr",
                    "--output", output_name,
                    "--scale-from", f"{width}x{height}",
                    "--panning", f"{width}x{height}"
                ])
                return True
            except Exception as e2:
                logger.error(f"Fallback failed: {e2}")
                return False

    def restore(self):
        if self.output_name:
            try:
                logger.info(f"Restoring display on {self.output_name}")
                # Reset scale to 1x1
                subprocess.check_call([
                    "xrandr",
                    "--output", self.output_name,
                    "--scale", "1x1",
                    "--panning", "0x0"
                ])
                
                # Restore original mode if needed
                if self.original_mode:
                     subprocess.check_call(["xrandr", "--output", self.output_name, "--mode", self.original_mode])
                
                # Clean up created mode
                if self.created_mode_name:
                    try:
                        subprocess.check_call(["xrandr", "--delmode", self.output_name, self.created_mode_name])
                        subprocess.check_call(["xrandr", "--rmmode", self.created_mode_name])
                    except:
                        pass

            except Exception as e:
                logger.error(f"Failed to restore resolution: {e}")
