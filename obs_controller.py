"""APC Macropad — OBS WebSocket controller."""

import asyncio
import json
import time
import websockets


class ObsController:
    """Async OBS WebSocket client (protocol v5)."""

    def __init__(self, host="localhost", port=4455, password="", log_fn=None):
        self.url = f"ws://{host}:{port}"
        self.password = password
        self._log = log_fn or (lambda *a, **kw: None)
        self._ws = None
        self._request_id = 0
        self._connected = False
        self._pending = {}  # request_id → asyncio.Event + result
        self._reconnect_delay = 2

    @property
    def connected(self):
        return self._connected

    async def connect(self):
        """Connect and authenticate with OBS WebSocket."""
        try:
            self._ws = await asyncio.wait_for(
                websockets.connect(self.url, ping_interval=10, ping_timeout=5),
                timeout=5,
            )
        except Exception as e:
            self._log("error", f"OBS WebSocket connection failed: {e}")
            return False

        hello = json.loads(await self._ws.recv())
        if hello.get("op") != 0:
            self._log("error", "Unexpected OBS hello message")
            return False

        identify = {"op": 1, "d": {"rpcVersion": 1}}
        if self.password:
            identify["d"]["authentication"] = self._build_auth(self.password, hello["d"])

        await self._ws.send(json.dumps(identify))
        response = json.loads(await self._ws.recv())

        if response.get("op") == 2:
            self._connected = True
            self._log("info", "Connected to OBS WebSocket")
            return True
        else:
            self._log("error", f"OBS auth failed: {response}")
            return False

    def _build_auth(self, password, hello_data):
        import base64
        import hashlib

        auth_info = hello_data.get("authentication", {})
        salt = auth_info.get("salt", "")
        challenge = auth_info.get("challenge", "")

        secret = base64.b64encode(
            hashlib.sha256((password + salt).encode()).digest()
        ).decode()
        auth_response = base64.b64encode(
            hashlib.sha256(secret.encode() + challenge.encode()).digest()
        ).decode()

        return auth_response

    async def disconnect(self):
        self._connected = False
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def send(self, request_type, request_data=None):
        """Send a request to OBS and wait for response."""
        if not self._connected or not self._ws:
            return None

        self._request_id += 1
        rid = str(self._request_id)
        msg = {"op": 6, "d": {"requestType": request_type, "requestId": rid}}
        if request_data:
            msg["d"]["requestData"] = request_data

        try:
            await self._ws.send(json.dumps(msg))
            # Wait for response (simple: read next message — production code
            # should match requestId, but OBS responds in order for requests)
            while True:
                raw = await asyncio.wait_for(self._ws.recv(), timeout=5)
                resp = json.loads(raw)
                if resp.get("op") == 7 and resp.get("d", {}).get("requestId") == rid:
                    return resp["d"]
                # skip events (op 5)
        except Exception as e:
            self._log("error", f"OBS request '{request_type}' failed: {e}")
            self._connected = False
            return None

    # ── Convenience Methods ──────────────────────────────────────

    async def set_scene(self, scene_name):
        return await self.send("SetCurrentProgramScene", {"sceneName": scene_name})

    async def get_scenes(self):
        resp = await self.send("GetSceneList")
        return resp.get("responseData", {}).get("scenes", []) if resp else []

    async def toggle_stream(self):
        status = await self.send("GetStreamStatus")
        if not status:
            return
        active = status.get("responseData", {}).get("outputActive", False)
        if active:
            await self.send("StopStream")
        else:
            await self.send("StartStream")

    async def toggle_record(self):
        status = await self.send("GetRecordStatus")
        if not status:
            return
        active = status.get("responseData", {}).get("outputActive", False)
        if active:
            await self.send("StopRecord")
        else:
            await self.send("StartRecord")

    async def toggle_virtualcam(self):
        status = await self.send("GetVirtualCamStatus")
        if not status:
            return
        active = status.get("responseData", {}).get("outputActive", False)
        if active:
            await self.send("StopVirtualCam")
        else:
            await self.send("StartVirtualCam")

    async def set_source_visibility(self, scene_name, source_name, visible):
        """Set source visibility in a specific scene."""
        # Get scene item ID
        resp = await self.send("GetSceneItemList", {"sceneName": scene_name})
        if not resp:
            return
        items = resp.get("responseData", {}).get("sceneItems", [])
        item_id = None
        for item in items:
            if item.get("sourceName") == source_name:
                item_id = item["sceneItemId"]
                break
        if item_id is None:
            self._log("warning", f"Source '{source_name}' not found in scene '{scene_name}'")
            return
        await self.send("SetSceneItemEnabled", {
            "sceneName": scene_name,
            "sceneItemId": item_id,
            "sceneItemEnabled": visible,
        })

    async def toggle_source_mute(self, source_name):
        resp = await self.send("GetInputMute", {"inputName": source_name})
        if not resp:
            return
        muted = resp.get("responseData", {}).get("inputMuted", False)
        await self.send("SetInputMute", {"inputName": source_name, "inputMuted": not muted})

    async def set_volume(self, source_name, volume_db):
        """Set volume in dB (OBS uses mul in 0..1 range, but we expose dB)."""
        await self.send("SetInputVolume", {
            "inputName": source_name,
            "inputVolumeDb": volume_db,
        })

    async def get_source_filter_settings(self, source_name, filter_name):
        """Get current filter settings as a dict."""
        resp = await self.send("GetSourceFilter", {
            "sourceName": source_name,
            "filterName": filter_name,
        })
        if not resp:
            return None
        return resp.get("responseData", {}).get("filterSettings", {})

    async def set_filter_value(self, source_name, filter_name, setting, value):
        """Set a single filter setting value, preserving other settings.

        Fetches current settings, modifies the target key, and sends the
        complete merged settings object back (safest for plugin filters
        like shadertastic that store dotted-key settings).
        """
        current = await self.get_source_filter_settings(source_name, filter_name)
        if current is None:
            self._log("warning", f"Filter '{filter_name}' not found on '{source_name}'")
            return False

        current[setting] = value
        result = await self.send("SetSourceFilterSettings", {
            "sourceName": source_name,
            "filterName": filter_name,
            "filterSettings": current,
        })
        return result is not None

    async def get_current_scene(self):
        resp = await self.send("GetCurrentProgramScene")
        return resp.get("responseData", {}).get("currentProgramSceneName") if resp else None
