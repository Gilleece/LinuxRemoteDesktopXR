package com.lrdxr.client

import android.Manifest
import android.content.pm.PackageManager
import android.os.Bundle
import android.util.Log
import android.widget.Toast
import android.widget.Button
import android.widget.EditText
import android.widget.RadioGroup
import android.view.View
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import android.view.Choreographer
import org.java_websocket.client.WebSocketClient
import org.java_websocket.handshake.ServerHandshake
import org.json.JSONObject
import org.webrtc.*
import java.net.URI
import java.nio.ByteBuffer
import androidx.constraintlayout.widget.ConstraintLayout
import androidx.constraintlayout.widget.ConstraintSet

class MainActivity : AppCompatActivity() {

    private val TAG = "WebRTC_Client"
    
    companion object {
        private const val DEFAULT_STUN_SERVER = "stun:stun.l.google.com:19302"
        private const val DEFAULT_SIGNALING_PORT = 8080
    }
    
    // UI Elements
    private lateinit var surfaceView: SurfaceViewRenderer
    private lateinit var cursorView: View
    private lateinit var ipInput: EditText
    private lateinit var connectButton: Button
    private lateinit var disconnectButton: Button
    private lateinit var inputLayout: View
    private lateinit var resolutionGroup: RadioGroup
    private lateinit var rootLayout: ConstraintLayout
    
    // WebRTC & Network
    private lateinit var peerConnectionFactory: PeerConnectionFactory
    private lateinit var peerConnection: PeerConnection
    private var eglBase: EglBase? = null
    private var webSocketClient: WebSocketClient? = null
    
    // UI State & Logic
    private var streamWidth = 1920
    private var streamHeight = 1080
    private var lastNormX = 0.5f
    private var lastNormY = 0.5f
    
    private val hideUiHandler = android.os.Handler(android.os.Looper.getMainLooper())
    private val hideUiRunnable = Runnable {
        inputLayout.animate().alpha(0f).setDuration(500).withEndAction {
            inputLayout.visibility = View.GONE
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        // Initialize Views
        surfaceView = findViewById(R.id.surface_view)
        cursorView = findViewById(R.id.cursor_view)
        ipInput = findViewById(R.id.ip_input)
        connectButton = findViewById(R.id.connect_button)
        disconnectButton = findViewById(R.id.disconnect_button)
        inputLayout = findViewById(R.id.input_layout)
        resolutionGroup = findViewById(R.id.resolution_group)
        rootLayout = findViewById(R.id.root_layout)
        
        // Button Listeners
        connectButton.setOnClickListener {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
                ActivityCompat.requestPermissions(this, arrayOf(Manifest.permission.CAMERA, Manifest.permission.RECORD_AUDIO), 1)
            } else {
                startWebRTC()
            }
        }
        
        disconnectButton.setOnClickListener {
            disconnect()
        }
        
        surfaceView.setOnClickListener {
            showUi()
        }
    }
    
    // --- UI Hiding Logic ---

    private fun showUi() {
        inputLayout.visibility = View.VISIBLE
        inputLayout.alpha = 1f
        resetHideTimer()
    }
    
    private fun resetHideTimer() {
        hideUiHandler.removeCallbacks(hideUiRunnable)
        if (disconnectButton.visibility == View.VISIBLE) {
             hideUiHandler.postDelayed(hideUiRunnable, 3000)
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 1 && grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
            startWebRTC()
        } else {
            Toast.makeText(this, "Permissions required for WebRTC", Toast.LENGTH_LONG).show()
        }
    }

    // --- WebRTC Setup ---

    private fun startWebRTC() {
        try {
            updateUiState(connected = true)
            
            // Re-init WebRTC Stack
            initWebRTC()
            connectSignaling()
        } catch (e: Exception) {
            Log.e(TAG, "Failed to start WebRTC", e)
            runOnUiThread {
                Toast.makeText(this, "Error: ${e.message}", Toast.LENGTH_LONG).show()
                disconnect()
            }
        }
    }
    
    private fun disconnect() {
        try {
            webSocketClient?.close()
            peerConnection.close()
            peerConnectionFactory.dispose()
            eglBase?.release()
            eglBase = null
            
            runOnUiThread {
                updateUiState(connected = false)
                surfaceView.clearImage()
                surfaceView.release()
                showUi()
                hideUiHandler.removeCallbacks(hideUiRunnable)
            }
        } catch (e: Exception) {
            Log.e(TAG, "Error disconnecting", e)
        }
    }

    private fun updateUiState(connected: Boolean) {
        if (connected) {
            connectButton.visibility = View.GONE
            disconnectButton.visibility = View.VISIBLE
            ipInput.isEnabled = false
            resolutionGroup.visibility = View.GONE
            resetHideTimer()
        } else {
            connectButton.visibility = View.VISIBLE
            disconnectButton.visibility = View.GONE
            ipInput.isEnabled = true
            resolutionGroup.visibility = View.VISIBLE
            cursorView.visibility = View.GONE
        }
    }

    private fun initWebRTC() {
        eglBase = EglBase.create()
        
        surfaceView.init(eglBase?.eglBaseContext, null)
        surfaceView.setMirror(false)
        
        // CRITICAL FIX: Enable Hardware Scaler to allow smooth resizing on Quest.
        // If false, resizing the window forces a full re-buffer which causes black screens/stutter.
        surfaceView.setEnableHardwareScaler(true) 
        
        // Use ASPECT_FIT to ensure we see the whole desktop (with black bars if needed)
        surfaceView.setScalingType(RendererCommon.ScalingType.SCALE_ASPECT_FIT)

        // Resize Listener: Only recalculate cursor position, do not re-init renderer
        surfaceView.addOnLayoutChangeListener { v, left, top, right, bottom, oldLeft, oldTop, oldRight, oldBottom ->
            if (left != oldLeft || top != oldTop || right != oldRight || bottom != oldBottom) {
                // Log.d(TAG, "Window Resized: ${right-left}x${bottom-top}")
                // Recalculate cursor immediately so it doesn't drift
                updateCursorPosition()
            }
        }

        val options = PeerConnectionFactory.InitializationOptions.builder(this)
            .setEnableInternalTracer(false)
            .createInitializationOptions()
        PeerConnectionFactory.initialize(options)
        
        val videoEncoderFactory = HardwareVideoEncoderFactory(eglBase?.eglBaseContext, true, true)
        val videoDecoderFactory = DefaultVideoDecoderFactory(eglBase?.eglBaseContext)

        peerConnectionFactory = PeerConnectionFactory.builder()
            .setVideoEncoderFactory(videoEncoderFactory)
            .setVideoDecoderFactory(videoDecoderFactory)
            .createPeerConnectionFactory()
            
        val rtcConfig = PeerConnection.RTCConfiguration(
            listOf(PeerConnection.IceServer.builder(DEFAULT_STUN_SERVER).createIceServer())
        )
        
        peerConnection = peerConnectionFactory.createPeerConnection(rtcConfig, object : PeerConnection.Observer {
            override fun onSignalingChange(state: PeerConnection.SignalingState?) {}
            override fun onIceConnectionChange(state: PeerConnection.IceConnectionState?) { 
                Log.d(TAG, "ICE Connection State: $state") 
                if (state == PeerConnection.IceConnectionState.CONNECTED) {
                    runOnUiThread { 
                        Toast.makeText(this@MainActivity, "ICE Connected!", Toast.LENGTH_SHORT).show()
                        resetHideTimer()
                    }
                } else if (state == PeerConnection.IceConnectionState.FAILED) {
                    runOnUiThread {
                        Toast.makeText(this@MainActivity, "ICE Failed", Toast.LENGTH_SHORT).show()
                        disconnect()
                    }
                }
            }
            override fun onIceConnectionReceivingChange(b: Boolean) {}
            override fun onIceGatheringChange(state: PeerConnection.IceGatheringState?) {}
            override fun onIceCandidate(candidate: IceCandidate?) {
                if (candidate != null) sendIceCandidate(candidate)
            }
            override fun onIceCandidatesRemoved(candidates: Array<out IceCandidate>?) {}
            override fun onAddStream(stream: MediaStream?) {
                Log.d(TAG, "Stream added")
                if (stream?.videoTracks?.isNotEmpty() == true) {
                    val track = stream.videoTracks[0]
                    track.addSink(ProxyVideoSink())
                }
            }
            override fun onRemoveStream(stream: MediaStream?) {}
            override fun onDataChannel(channel: DataChannel?) {
                channel?.registerObserver(object : DataChannel.Observer {
                    override fun onBufferedAmountChange(l: Long) {}
                    override fun onStateChange() {}
                    override fun onMessage(buffer: DataChannel.Buffer?) {
                        if (buffer != null && !buffer.binary) return
                        val data = buffer?.data ?: return
                        if (data.remaining() == 8) {
                            val normX = data.getFloat()
                            val normY = data.getFloat()
                            Log.d(TAG, "Received cursor: $normX, $normY")
                            runOnUiThread {
                                updateCursorPosition(normX, normY)
                            }
                        }
                    }
                })
            }
            override fun onRenegotiationNeeded() {}
            override fun onAddTrack(receiver: RtpReceiver?, streams: Array<out MediaStream>?) {}
        })!!
    }

    // --- Cursor Logic (The Fix for Letterboxing) ---

    private fun updateCursorPosition(normX: Float = lastNormX, normY: Float = lastNormY) {
        // Store last known position for when we resize
        lastNormX = normX
        lastNormY = normY

        val viewWidth = surfaceView.width.toFloat()
        val viewHeight = surfaceView.height.toFloat()
        
        // Safety check to prevent divide by zero before layout is ready
        if (viewWidth == 0f || viewHeight == 0f || streamWidth == 0 || streamHeight == 0) return

        val videoAspectRatio = streamWidth.toFloat() / streamHeight.toFloat()
        val viewAspectRatio = viewWidth / viewHeight
        
        var actualWidth = viewWidth
        var actualHeight = viewHeight
        var xOffset = 0f
        var yOffset = 0f
        
        // Calculate the "Black Bars"
        if (viewAspectRatio > videoAspectRatio) {
            // Window is wider than video (Black bars on Left/Right)
            actualWidth = viewHeight * videoAspectRatio
            xOffset = (viewWidth - actualWidth) / 2f
        } else {
            // Window is taller than video (Black bars on Top/Bottom)
            actualHeight = viewWidth / videoAspectRatio
            yOffset = (viewHeight - actualHeight) / 2f
        }
        
        // Map normalized coordinates (0.0 - 1.0) to the actual video rect
        cursorView.x = xOffset + (normX * actualWidth)
        cursorView.y = yOffset + (normY * actualHeight)
        
        if (cursorView.visibility != View.VISIBLE) {
            cursorView.visibility = View.VISIBLE
        }
    }

    // --- Signaling (WebSocket) ---

    private fun connectSignaling() {
        val ip = ipInput.text.toString()
        val url = "ws://$ip:$DEFAULT_SIGNALING_PORT/ws"
        val uri = URI(url)
        
        // Capture resolution selection
        var reqWidth = 0
        var reqHeight = 0
        val selectedId = resolutionGroup.checkedRadioButtonId
        if (selectedId == R.id.res_1080p) {
            reqWidth = 1920
            reqHeight = 1080
        } else if (selectedId == R.id.res_1440p) {
            reqWidth = 2560
            reqHeight = 1440
        }
        // If native (default), keep 0
        
        webSocketClient = object : WebSocketClient(uri) {
            override fun onOpen(handshakedata: ServerHandshake?) {
                Log.d(TAG, "WebSocket Connected")
                
                streamWidth = reqWidth
                streamHeight = reqHeight
                
                val json = JSONObject()
                json.put("type", "register")
                json.put("role", "client")
                json.put("width", reqWidth)
                json.put("height", reqHeight)
                
                send(json.toString())
            }

            override fun onMessage(message: String?) {
                handleMessage(message)
            }

            override fun onClose(code: Int, reason: String?, remote: Boolean) {
                runOnUiThread { Toast.makeText(this@MainActivity, "WS Closed: $reason", Toast.LENGTH_SHORT).show() }
            }

            override fun onError(ex: Exception?) {
                runOnUiThread { Toast.makeText(this@MainActivity, "WS Error", Toast.LENGTH_SHORT).show() }
            }
        }
        webSocketClient?.connect()
    }

    private fun handleMessage(message: String?) {
        message ?: return
        try {
            val json = JSONObject(message)
            val type = json.getString("type")

            if (type == "offer") {
                val sdp = json.getString("sdp")
                peerConnection.setRemoteDescription(SimpleSdpObserver(), SessionDescription(SessionDescription.Type.OFFER, sdp))
                peerConnection.createAnswer(object : SimpleSdpObserver() {
                    override fun onCreateSuccess(desc: SessionDescription?) {
                        peerConnection.setLocalDescription(SimpleSdpObserver(), desc)
                        val answerJson = JSONObject()
                        answerJson.put("type", "answer")
                        answerJson.put("sdp", desc?.description)
                        send(answerJson.toString())
                    }
                }, MediaConstraints())
            } else if (type == "ice-candidate") {
                val candidate = IceCandidate(
                    json.getString("sdpMid"),
                    json.getInt("sdpMLineIndex"),
                    json.getString("candidate")
                )
                peerConnection.addIceCandidate(candidate)
            }
        } catch (e: Exception) {
            Log.e(TAG, "Error handling message", e)
        }
    }

    private fun send(message: String) {
        webSocketClient?.send(message)
    }

    private fun sendIceCandidate(candidate: IceCandidate) {
        val json = JSONObject()
        json.put("type", "ice-candidate")
        json.put("sdpMid", candidate.sdpMid)
        json.put("sdpMLineIndex", candidate.sdpMLineIndex)
        json.put("candidate", candidate.sdp)
        send(json.toString())
    }

    open inner class SimpleSdpObserver : SdpObserver {
        override fun onCreateSuccess(desc: SessionDescription?) {}
        override fun onSetSuccess() {}
        override fun onCreateFailure(s: String?) { Log.e(TAG, "SDP Error: $s") }
        override fun onSetFailure(s: String?) { Log.e(TAG, "SDP Error: $s") }
    }

    private inner class ProxyVideoSink : VideoSink {
        override fun onFrame(frame: VideoFrame) {
            if (frame.buffer.width != streamWidth || frame.buffer.height != streamHeight) {
                Log.d(TAG, "Video resolution changed: ${frame.buffer.width}x${frame.buffer.height}")
                
                streamWidth = frame.buffer.width
                streamHeight = frame.buffer.height
                
                runOnUiThread {
                    updateVideoLayout(streamWidth, streamHeight)
                }
            }
            surfaceView.onFrame(frame)
        }
    }

    private fun updateVideoLayout(width: Int, height: Int) {
        runOnUiThread {
            val set = ConstraintSet()
            set.clone(rootLayout)
            val ratio = "$width:$height"
            set.setDimensionRatio(surfaceView.id, ratio)
            set.applyTo(rootLayout)
        }
    }
}