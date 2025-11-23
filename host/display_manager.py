import subprocess
import re
import logging
import os

logger = logging.getLogger(__name__)

class DisplayManager:
    def __init__(self, resolution_strategy="resize_display", virtual_output="HDMI-1"):
        self.original_mode = None
        self.output_name = None
        self.created_mode_name = None
        self.resolution_strategy = resolution_strategy
        self.virtual_output = virtual_output
        self.using_virtual = False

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

    def setup_virtual_display(self, width, height, refresh_rate=60):
        """
        Enables a disconnected output (virtual_output) with the requested resolution
        and disables the primary physical display.
        """
        if self.resolution_strategy != "virtual_display":
            return False

        logger.info(f"Setting up virtual display on {self.virtual_output} at {width}x{height}")
        
        # 1. Get current primary (to disable later)
        primary, _ = self.get_connected_output()
        if not primary:
            logger.warning("Could not determine primary display to disable.")
            # Try to find any connected display to be safe
            try:
                output = subprocess.check_output(["xrandr"]).decode("utf-8")
                match = re.search(r"^(\S+) connected", output, re.MULTILINE)
                if match:
                    primary = match.group(1)
            except:
                pass

        if primary:
            self.output_name = primary # Save primary to restore it later
            # Save to file for the shell script to find if python crashes
            try:
                with open(".lrdxr_last_primary", "w") as f:
                    f.write(primary)
            except Exception as e:
                logger.error(f"Failed to write primary display state: {e}")
        
        mode_name = f"{width}x{height}_LRDXR"
        self.created_mode_name = mode_name

        try:
            # 2. Create mode
            cvt_out = subprocess.check_output(["cvt", str(width), str(height), str(refresh_rate)]).decode("utf-8")
            modeline = re.search(r"Modeline\s+\".*?\"\s+(.*)", cvt_out).group(1)
            
            try:
                subprocess.check_call(["xrandr", "--newmode", mode_name] + modeline.split())
            except subprocess.CalledProcessError:
                pass # Mode exists

            subprocess.check_call(["xrandr", "--addmode", self.virtual_output, mode_name])
            
            # 3. Enable Virtual, Disable Physical
            # We must be careful not to leave the system with NO screens.
            # Enable virtual first?
            logger.info(f"Enabling {self.virtual_output} and disabling {primary}")
            
            subprocess.check_call([
                "xrandr",
                "--output", self.virtual_output, "--mode", mode_name, "--primary",
                "--output", primary, "--off"
            ])
            
            self.using_virtual = True
            return True

        except Exception as e:
            logger.error(f"Failed to setup virtual display: {e}")
            # Try to recover immediately
            if primary:
                subprocess.call(["xrandr", "--output", primary, "--auto"])
            return False

    def restore(self):
        # Clean up state file
        if os.path.exists(".lrdxr_last_primary"):
            try:
                os.remove(".lrdxr_last_primary")
            except:
                pass

        if self.using_virtual:
            try:
                logger.info("Restoring physical display...")
                # Re-enable physical, disable virtual
                # We need to know the physical output name. We stored it in self.output_name
                if self.output_name:
                    subprocess.check_call(["xrandr", "--output", self.output_name, "--auto", "--primary"])
                
                subprocess.check_call(["xrandr", "--output", self.virtual_output, "--off"])
                
                # Clean up mode
                if self.created_mode_name:
                     subprocess.call(["xrandr", "--delmode", self.virtual_output, self.created_mode_name])
                     subprocess.call(["xrandr", "--rmmode", self.created_mode_name])
                
                self.using_virtual = False
                return
            except Exception as e:
                logger.error(f"Failed to restore virtual display: {e}")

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
