import argparse
import asyncio
import json
import logging
import sys
import time
import threading
import struct
import os
import subprocess
import json

from pynput import mouse

import gi
gi.require_version('Gst', '1.0')
gi.require_version('GstWebRTC', '1.0')
gi.require_version('GstSdp', '1.0')
try:
    gi.require_version('Gdk', '3.0')
except ValueError:
    pass 
from gi.repository import Gst, GstWebRTC, GstSdp, GLib, Gdk

from aiohttp import ClientSession
from display_manager import DisplayManager

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)



class WebRTCStreamer:
    def __init__(self, config):
        self.config = config
        self.signaling_url = config['signaling_url']
        self.pipeline = None
        self.webrtcbin = None
        self.session = None
        self.ws = None
        self.loop = asyncio.get_event_loop()
        self.glib_loop = GLib.MainLoop()
        self.frame_count = 0
        self.last_time = time.time()
        self.data_channel = None
        self.mouse_listener = None
        self.cursor_packet_count = 0
        self.last_cursor_time = 0
        self.display_manager = DisplayManager(
            resolution_strategy=config.get('resolution_strategy', 'resize_display'),
            virtual_output=config.get('virtual_output_name', 'HDMI-1')
        )
        self.running = True
        self.target_bitrate = config.get('start_bitrate', 5000)
        self.min_bitrate = config.get('min_bitrate', 2000)
        self.max_bitrate = config.get('max_bitrate', 20000)
        self.current_bitrate = self.target_bitrate
        self.encoder_element = None
        self.capsfilter_scale = None
        
        # Get screen resolution for normalization
        self.update_screen_resolution()

    def update_screen_resolution(self):
        try:
            display = Gdk.Display.get_default()
            monitor = display.get_primary_monitor()
            geometry = monitor.get_geometry()
            self.screen_width = geometry.width
            self.screen_height = geometry.height
            logger.info(f"Screen resolution: {self.screen_width}x{self.screen_height}")
        except Exception as e:
            logger.warning(f"Failed to get screen resolution: {e}")
            self.screen_width = 1920
            self.screen_height = 1080

    def start_glib_loop(self):
        self.glib_loop.run()

    async def connect_signaling(self):
        self.session = ClientSession()
        try:
            self.ws = await self.session.ws_connect(self.signaling_url)
            await self.ws.send_json({'type': 'register', 'role': 'host'})
            logger.info("Connected to signaling server")
            asyncio.create_task(self.handle_messages())
        except Exception as e:
            logger.error(f"Failed to connect to signaling server: {e}")
            sys.exit(1)

    async def handle_messages(self):
        async for msg in self.ws:
            if msg.type == 1: # TEXT
                data = json.loads(msg.data)
                msg_type = data.get('type')
                
                if msg_type == 'offer':
                    logger.info("Received offer")
                    self.handle_offer(data['sdp'])
                elif msg_type == 'answer':
                    logger.info("Received answer")
                    self.handle_answer(data['sdp'])
                elif msg_type == 'ice-candidate':
                    logger.info("Received ICE candidate")
                    self.handle_ice_candidate(data['candidate'], data['sdpMid'], data['sdpMLineIndex'])
                elif msg_type == 'registered':
                    logger.info("Registered as host.")
                elif msg_type == 'client_connected':
                    req_width = data.get('width', 0)
                    req_height = data.get('height', 0)
                    
                    if req_width == 0 or req_height == 0:
                        # Native
                        width = self.screen_width
                        height = self.screen_height
                        logger.info(f"Client requested Native resolution. Using {width}x{height}")
                        # Restore native if needed
                        self.display_manager.restore()
                        time.sleep(1)
                        self.update_screen_resolution()
                    else:
                        width = req_width
                        height = req_height
                        logger.info(f"Client requested {width}x{height}")
                        
                        if self.config.get('resolution_strategy') == 'virtual_display':
                            # Use virtual display logic
                            if self.display_manager.setup_virtual_display(width, height):
                                time.sleep(2) # Wait for X11 to settle
                                # Debug: Log xrandr state to see what's happening
                                try:
                                    xrandr_state = subprocess.check_output(["xrandr"]).decode("utf-8")
                                    logger.info(f"XRandR State after virtual switch:\n{xrandr_state}")
                                except:
                                    pass
                                self.update_screen_resolution()
                        elif self.display_manager.create_and_set_mode(width, height):
                            time.sleep(2)
                            self.update_screen_resolution()
                    
                    # Update scaling caps if needed (for 'scale_video' strategy)
                    if self.capsfilter_scale:
                        target_w = width
                        target_h = height
                        if target_w == 0 or target_h == 0:
                            # If native requested, use current screen res
                            target_w = self.screen_width
                            target_h = self.screen_height
                            
                        logger.info(f"Setting scaling output to {target_w}x{target_h}")
                        caps = Gst.Caps.from_string(f"video/x-raw,width={target_w},height={target_h}")
                        self.capsfilter_scale.set_property("caps", caps)

                    # Calculate dynamic bitrate based on resolution if not set
                    # But we use config values now, so we just log it.
                    logger.info(f"Targeting bitrate {self.target_bitrate} Kbps")
                    
                    # Restart pipeline to ensure clean state
                    self.pipeline.set_state(Gst.State.NULL)
                    time.sleep(0.5)
                    self.pipeline.set_state(Gst.State.PLAYING)
                    
                    # Wait a bit for pipeline to start up
                    time.sleep(1)
                    
                    # Create data channel (Reliable for cursor)
                    self.webrtcbin.emit('create-data-channel', 'cursor', None)

                    promise = Gst.Promise.new_with_change_func(self.on_offer_created, None, None)
                    self.webrtcbin.emit('create-offer', None, promise)

                elif msg_type == 'client_disconnected':
                    logger.info("Client disconnected (signaling).")
                    self.handle_client_disconnect()

    def on_offer_created(self, promise, *args):
        promise.wait()
        reply = promise.get_reply()
        if not reply:
            logger.error("Failed to create offer")
            return
        offer = reply.get_value('offer')
        promise = Gst.Promise.new_with_change_func(self.on_local_description_set, None, None)
        self.webrtcbin.emit('set-local-description', offer, promise)
        
        sdp = offer.sdp.as_text()
        logger.info("Sending offer")
        asyncio.run_coroutine_threadsafe(
            self.ws.send_json({'type': 'offer', 'sdp': sdp}),
            self.loop
        )

    def handle_offer(self, sdp):
        res, sdp_msg = GstSdp.SDPMessage.new_from_text(sdp)
        offer = GstWebRTC.WebRTCSessionDescription.new(GstWebRTC.WebRTCSDPType.OFFER, sdp_msg)
        self.webrtcbin.emit('set-remote-description', offer, None)

    def handle_answer(self, sdp):
        res, sdp_msg = GstSdp.SDPMessage.new_from_text(sdp)
        answer = GstWebRTC.WebRTCSessionDescription.new(GstWebRTC.WebRTCSDPType.ANSWER, sdp_msg)
        promise = Gst.Promise.new_with_change_func(self.on_remote_description_set, None, None)
        self.webrtcbin.emit('set-remote-description', answer, promise)

    def on_local_description_set(self, promise, *args):
        promise.wait()
        reply = promise.get_reply()
        if reply:
            logger.info("Local description set")
        else:
            logger.error("Failed to set local description")

    def on_remote_description_set(self, promise, *args):
        promise.wait()
        reply = promise.get_reply()
        if reply:
            logger.info("Remote description set")
        else:
            logger.error("Failed to set remote description")

    def handle_ice_candidate(self, candidate, sdp_mid, sdp_mline_index):
        try:
            self.webrtcbin.emit('add-ice-candidate', sdp_mline_index, sdp_mid, candidate)
        except TypeError:
            self.webrtcbin.emit('add-ice-candidate', sdp_mline_index, candidate)

    def on_ice_candidate(self, _, mline_index, candidate):
        logger.info("Sending ICE candidate")
        asyncio.run_coroutine_threadsafe(
            self.ws.send_json({
                'type': 'ice-candidate',
                'candidate': candidate,
                'sdpMid': "video0",
                'sdpMLineIndex': mline_index
            }),
            self.loop
        )

    def on_ice_connection_state_notify(self, webrtcbin, pspec):
        state = webrtcbin.get_property("ice-connection-state")
        logger.info(f"ICE connection state changed to: {state}")
        if state in [GstWebRTC.WebRTCICEConnectionState.FAILED, 
                     GstWebRTC.WebRTCICEConnectionState.CLOSED,
                     GstWebRTC.WebRTCICEConnectionState.DISCONNECTED]:
             self.handle_client_disconnect()

    def handle_client_disconnect(self):
        logger.info("Client disconnected. Stopping streamer to trigger restart.")
        self.running = False

    def on_negotiation_needed(self, element):
        logger.info("Negotiation needed")

    def on_data_channel(self, webrtc, channel):
        logger.info(f"Data channel created: {channel.get_property('label')}")
        self.data_channel = channel
        self.start_mouse_capture()

    def start_mouse_capture(self):
        if self.mouse_listener:
            return
        
        logger.info("Starting mouse capture")
        self.mouse_listener = mouse.Listener(on_move=self.on_mouse_move)
        self.mouse_listener.start()

    def on_mouse_move(self, x, y):
        current_time = time.time()
        # Throttle to ~120Hz (8.33ms)
        if current_time - self.last_cursor_time < 0.008:
            return

        if self.data_channel and self.data_channel.get_property('ready-state') == GstWebRTC.WebRTCDataChannelState.OPEN:
            self.last_cursor_time = current_time
            
            norm_x = x / self.screen_width
            norm_y = y / self.screen_height
            
            data = struct.pack('>ff', float(norm_x), float(norm_y))
            gbytes = GLib.Bytes.new(data)
            self.data_channel.emit('send-data', gbytes)
            
            self.cursor_packet_count += 1
            if self.cursor_packet_count % 60 == 0:
                # logger.info(f"Sent cursor data: {x}, {y}")
                pass

    def update_bitrate(self, bitrate_kbps):
        if not self.encoder_element:
            return

        # If using VAAPI CQP, bitrate control is ignored. 
        # Only do this check if you want to be technically accurate.
        try:
             # Check if we are in CQP mode (rate-control == 1)
             rc = self.encoder_element.get_property("rate-control")
             if rc == 1:
                 logger.debug("Skipping bitrate update: Encoder is in CQP mode.")
                 return
        except:
            pass
        
        # Clamp
        bitrate_kbps = max(self.min_bitrate, min(bitrate_kbps, self.max_bitrate))
        
        if bitrate_kbps != self.current_bitrate:
            self.current_bitrate = bitrate_kbps
            logger.info(f"Adjusting bitrate to {bitrate_kbps} Kbps")
            try:
                self.encoder_element.set_property("bitrate", bitrate_kbps)
            except Exception as e:
                logger.warning(f"Failed to set bitrate: {e}")

    def build_pipeline(self):
        """
        Attempts to build the pipeline using available encoders in order of preference:
        1. NVIDIA (NVENC)
        2. VAAPI (Intel/AMD)
        3. Software (x264)

        Previously would try checking what was available before connecting but too many variables so just easier to quickly try each encoder in order of preference. 
        """
        encoders_to_try = ['nvidia', 'vaapi', 'software']
        
        for encoder_type in encoders_to_try:
            logger.info(f"Attempting to initialize {encoder_type.upper()} encoder...")
            if self.attempt_pipeline_creation(encoder_type):
                logger.info(f"Successfully initialized {encoder_type.upper()} pipeline.")
                return
            else:
                logger.warning(f"Failed to initialize {encoder_type.upper()} encoder. Moving onto next encoder.")
                # Clean up partial pipeline if it exists
                if self.pipeline:
                    self.pipeline.set_state(Gst.State.NULL)
                    self.pipeline = None
        
        logger.error("Failed to initialize ANY encoder pipeline, brillant. Exiting.")
        sys.exit(1)

    def attempt_pipeline_creation(self, encoder_type):
        self.pipeline = Gst.Pipeline.new("pipeline")
        
        try:
            # Common Elements
            ximagesrc = Gst.ElementFactory.make("ximagesrc", "ximagesrc0")
            if not ximagesrc: raise Exception("Failed to create ximagesrc")
            ximagesrc.set_property("use-damage", False)
            ximagesrc.set_property("show-pointer", True)

            videoconvert = Gst.ElementFactory.make("videoconvert", "videoconvert0")
            if not videoconvert: raise Exception("Failed to create videoconvert")
            
            # Scaling (if needed)
            videoscale = Gst.ElementFactory.make("videoscale", "videoscale0")
            if not videoscale: raise Exception("Failed to create videoscale")
            
            # Queue
            queue = Gst.ElementFactory.make("queue", "queue0")
            if not queue: raise Exception("Failed to create queue")
            queue.set_property("max-size-buffers", 0)
            queue.set_property("max-size-time", 100 * 1000 * 1000)
            queue.set_property("max-size-bytes", 0)

            # Cap framerate
            caps_rate = Gst.ElementFactory.make("capsfilter", "caps_rate")
            rate_caps = Gst.Caps.from_string("video/x-raw,framerate=30/1") 
            caps_rate.set_property("caps", rate_caps)

            # Capsfilter for scaling resolution
            capsfilter_scale = Gst.ElementFactory.make("capsfilter", "capsfilter_scale")
            if not capsfilter_scale: raise Exception("Failed to create capsfilter_scale")
            self.capsfilter_scale = capsfilter_scale

            elements = [ximagesrc, videoconvert, videoscale, queue, caps_rate, capsfilter_scale]
            
            # Encoder Specifics
            if encoder_type == 'nvidia':
                self.setup_nvidia_encoder(elements)
            elif encoder_type == 'vaapi':
                self.setup_vaapi_encoder(elements)
            elif encoder_type == 'software':
                self.setup_software_encoder(elements)
            else:
                raise Exception(f"Unknown encoder type: {encoder_type}")

            # Common Payloader and WebRTCBin
            rtph264pay = Gst.ElementFactory.make("rtph264pay", "rtph264pay0")
            if not rtph264pay: raise Exception("Failed to create rtph264pay")
            rtph264pay.set_property("config-interval", -1) # Don't send SPS/PPS repeatedly unless asked
            rtph264pay.set_property("mtu", 1200) # Slightly lower MTU helps with WebRTC overhead
            rtph264pay.set_property("aggregate-mode", 1) # Zero-latency packetization
            rtph264pay.set_property("perfect-rtptime", True)
            
            self.webrtcbin = Gst.ElementFactory.make("webrtcbin", "sendrecv")
            if not self.webrtcbin: raise Exception("Failed to create webrtcbin")
            self.webrtcbin.set_property("bundle-policy", "max-bundle")
            self.webrtcbin.set_property("stun-server", self.config.get('stun_server', "stun://stun.l.google.com:19302"))
            
            elements.extend([rtph264pay, self.webrtcbin])

            # Add all elements
            for elem in elements:
                self.pipeline.add(elem)

            # Link elements
            for i in range(len(elements) - 1):
                if not elements[i].link(elements[i+1]):
                    raise Exception(f"Failed to link element {elements[i].get_name()} to {elements[i+1].get_name()}")

            return True

        except Exception as e:
            logger.warning(f"{encoder_type} encoder not available on this system: {e}")
            return False

    def setup_nvidia_encoder(self, elements):
        capsfilter = Gst.ElementFactory.make("capsfilter", "capsfilter_enc_in")
        caps = Gst.Caps.from_string("video/x-raw,format=NV12")
        capsfilter.set_property("caps", caps)
        
        nvvideoconvert = Gst.ElementFactory.make("nvvideoconvert", "nvvideoconvert0")
        if not nvvideoconvert: raise Exception("nvvideoconvert not found")
        
        nvh264enc = Gst.ElementFactory.make("nvh264enc", "nvh264enc0")
        if not nvh264enc: raise Exception("nvh264enc not found")
        
        nvh264enc.set_property("bitrate", self.target_bitrate)
        nvh264enc.set_property("zerolatency", True)
        nvh264enc.set_property("preset", "low-latency-hq")
        
        self.encoder_element = nvh264enc
        
        # Queue before encoder is good practice
        queue_enc = Gst.ElementFactory.make("queue", "queue_enc")
        
        elements.extend([capsfilter, nvvideoconvert, queue_enc, nvh264enc])

    def setup_vaapi_encoder(self, elements):
        # Create capsfilter for format conversion
        capsfilter = Gst.ElementFactory.make("capsfilter", "capsfilter_enc_in")
        caps = Gst.Caps.from_string("video/x-raw,format=RGBA")
        capsfilter.set_property("caps", caps)
        
        # Create VAAPI postprocessor
        vaapipostproc = Gst.ElementFactory.make("vaapipostproc", "vaapipostproc0")
        if not vaapipostproc: raise Exception("vaapipostproc not found")
        
        # Create VAAPI H264 encoder
        vaapih264enc = Gst.ElementFactory.make("vaapih264enc", "vaapih264enc0")
        if not vaapih264enc: raise Exception("vaapih264enc not found")
        
        # Configure encoder for Constant Quality mode
        rate_control = 1  # CQP (Constant Quality)
        vaapih264enc.set_property("rate-control", rate_control)
        
        quality_level = 3  # 1-7 scale for VAAPI, lower is better
        vaapih264enc.set_property("quality-level", quality_level)
        
        keyframe_period = 120
        vaapih264enc.set_property("keyframe-period", keyframe_period)

        # Queue before encoder
        queue_enc = Gst.ElementFactory.make("queue", "queue_enc")
        queue_enc.set_property("max-size-buffers", 0) 
        queue_enc.set_property("max-size-time", 100 * 1000 * 1000)
        queue_enc.set_property("max-size-bytes", 0)
        queue_enc.set_property("leaky", 2)
        
        self.encoder_element = vaapih264enc        
        elements.extend([capsfilter, vaapipostproc, queue_enc, vaapih264enc])

    def setup_software_encoder(self, elements):
        capsfilter = Gst.ElementFactory.make("capsfilter", "capsfilter_enc_in")
        caps = Gst.Caps.from_string("video/x-raw,format=I420")
        capsfilter.set_property("caps", caps)
        
        x264enc = Gst.ElementFactory.make("x264enc", "x264enc0")
        if not x264enc: raise Exception("x264enc not found")
        
        x264enc.set_property("bitrate", self.target_bitrate)
        x264enc.set_property("tune", "zerolatency")
        x264enc.set_property("speed-preset", "ultrafast")
        x264enc.set_property("key-int-max", 30)
        
        self.encoder_element = x264enc
        
        # Queue before encoder
        queue_enc = Gst.ElementFactory.make("queue", "queue_enc")
        
        elements.extend([capsfilter, queue_enc, x264enc])

        self.webrtcbin.connect('on-ice-candidate', self.on_ice_candidate)
        self.webrtcbin.connect('on-negotiation-needed', self.on_negotiation_needed)
        self.webrtcbin.connect('on-data-channel', self.on_data_channel)
        self.webrtcbin.connect('notify::ice-connection-state', self.on_ice_connection_state_notify)
        
        # FPS Probe
        rtppay_src_pad = rtph264pay.get_static_pad('src')
        rtppay_src_pad.add_probe(Gst.PadProbeType.BUFFER, self.fps_probe, None)

    def fps_probe(self, pad, info, user_data):
        self.frame_count += 1
        current_time = time.time()
        if current_time - self.last_time >= 1.0:
            fps = self.frame_count / (current_time - self.last_time)
            print(f"Pipeline active - Streaming at {fps:.2f} FPS")
            self.frame_count = 0
            self.last_time = current_time
        return Gst.PadProbeReturn.OK

    def bus_call(self, bus, msg, *args):
        if msg.type == Gst.MessageType.ERROR:
            err, debug = msg.parse_error()
            logger.error(f"Pipeline error: {err}, {debug}")
            sys.exit(1)
        elif msg.type == Gst.MessageType.WARNING:
            err, debug = msg.parse_warning()
            logger.warning(f"Pipeline warning: {err}, {debug}")
        elif msg.type == Gst.MessageType.EOS:
            logger.info("End of stream")
            sys.exit(0)
        return True

    def start(self):
        Gst.init(None)
        self.build_pipeline()
        
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect('message', self.bus_call, None)
        
        self.pipeline.set_state(Gst.State.PLAYING)
        logger.info("Pipeline started")
        
        # Start GLib loop in a separate thread
        t = threading.Thread(target=self.start_glib_loop)
        t.daemon = True
        t.start()

    def stop(self):
        self.running = False
        if self.pipeline:
            self.pipeline.set_state(Gst.State.NULL)
        if self.ws:
            asyncio.create_task(self.ws.close())
        if self.session:
            asyncio.create_task(self.session.close())
        if self.mouse_listener:
            self.mouse_listener.stop()

    async def run(self):
        self.start()
        await self.connect_signaling()
        
        # Keep running
        while self.running:
            await asyncio.sleep(0.1)
        
        # Cleanup
        self.stop()

async def main():
    parser = argparse.ArgumentParser(description="WebRTC Host Streamer")
    parser.add_argument('--config', default='config.json', help="Path to config file")
    args = parser.parse_args()

    # Load config
    config_path = os.path.join(os.path.dirname(__file__), args.config)
    try:
        with open(config_path, 'r') as f:
            config = json.load(f)
    except FileNotFoundError:
        logger.warning(f"Config file not found at {config_path}, using defaults")
        config = {
            "signaling_url": "http://127.0.0.1:8080/ws",
            "resolution_strategy": "resize_display"
        }

    while True:
        logger.info("Starting new session...")
        streamer = WebRTCStreamer(config)
        try:
            await streamer.run()
        except Exception as e:
            logger.error(f"Streamer crashed: {e}")
        finally:
            streamer.display_manager.restore()
        
        logger.info("Session ended. Waiting 2 seconds before restart...")
        await asyncio.sleep(2)

if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass