import asyncio
import ipaddress
import json
import os
import socket

import aioice.ice as aioice_ice
import aioice.stun as stun
from aiohttp import web, WSMsgType
from aiortc import RTCIceCandidate, RTCPeerConnection, RTCSessionDescription
from aiortc.contrib.media import MediaRelay
from aiortc.sdp import candidate_from_sdp
from dotenv import load_dotenv

from ratelimit import RateLimiter
from voice_token import verify_token

load_dotenv()

VOICE_PORT = int(os.getenv("VOICE_PORT", "20002"))
VOICE_PUBLIC_IP = (os.getenv("VOICE_PUBLIC_IP") or "").strip()
VOICE_SECRET = os.getenv("VOICE_TOKEN_SECRET") or os.getenv("SECRET_KEY") or ""
PING_BUDGET = RateLimiter(per_minute=120, burst=30)

relay = MediaRelay()
rooms = {}
conf_states = {}
conf_ss_keys = {}
_default_ip_cache = None
_host_ip_cache = {}


def _detect_primary_ip():
    global _default_ip_cache
    if _default_ip_cache:
        return _default_ip_cache
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        _default_ip_cache = ip
        return ip
    except Exception:
        return "127.0.0.1"


def _resolve_candidate_ip(request_host=None):
    if VOICE_PUBLIC_IP:
        return VOICE_PUBLIC_IP
    if request_host:
        host = request_host.split(":", 1)[0].strip()
        if host in ("localhost", "127.0.0.1"):
            return "127.0.0.1"
        if host in _host_ip_cache:
            return _host_ip_cache[host]
        if host:
            try:
                ip = socket.gethostbyname(host)
                if ipaddress.ip_address(ip).version == 4:
                    _host_ip_cache[host] = ip
                    return ip
            except Exception:
                pass
    return _detect_primary_ip()


def _conf_id_from_call(call_id):
    if isinstance(call_id, str) and call_id.startswith("conf:"):
        return call_id.split(":", 1)[1]
    return None


def _can_publish(call_id, user_id, kind):
    cid = _conf_id_from_call(call_id)
    if cid is None:
        return True
    state = conf_states.get(cid)
    if state is None:
        return False
    if user_id in (state.get("bans") or []):
        return False
    if kind == "audio":
        return user_id in (state.get("speakers") or [])
    if kind == "video":
        return state.get("screen_share") == user_id
    return False


class _MuxTransport:
    def __init__(self, mux, protocol, sockname):
        self._mux = mux
        self._protocol = protocol
        self._sockname = sockname
        self._closed = False

    def get_extra_info(self, name, default=None):
        if name == "sockname":
            return self._sockname
        if name == "socket":
            return self._mux.sock
        return default

    def sendto(self, data, addr=None):
        if self._closed or addr is None:
            return
        self._mux.bind_addr(addr, self._protocol)
        self._mux.sendto(data, addr)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._mux.unregister(self._protocol)
        self._protocol.connection_lost(None)


class _MuxEndpointProtocol(asyncio.DatagramProtocol):
    def __init__(self, mux):
        self._mux = mux

    def connection_made(self, transport):
        self._mux.transport = transport
        sock = transport.get_extra_info("socket")
        self._mux.sock = sock
        if sock is not None:
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
            except OSError:
                pass

    def datagram_received(self, data, addr):
        self._mux.datagram_received(data, (addr[0], addr[1]))


class UdpMux:
    def __init__(self, port):
        self.port = port
        self.transport = None
        self.sock = None
        self.ufrag_map = {}
        self.addr_map = {}

    async def start(self):
        loop = asyncio.get_running_loop()
        await loop.create_datagram_endpoint(
            lambda: _MuxEndpointProtocol(self),
            local_addr=("0.0.0.0", self.port),
        )

    def register(self, ufrag, protocol):
        if ufrag:
            self.ufrag_map[ufrag] = protocol

    def bind_addr(self, addr, protocol):
        self.addr_map[(addr[0], addr[1])] = protocol

    def unregister(self, protocol):
        for k in [k for k, v in self.ufrag_map.items() if v is protocol]:
            self.ufrag_map.pop(k, None)
        for k in [k for k, v in self.addr_map.items() if v is protocol]:
            self.addr_map.pop(k, None)

    def sendto(self, data, addr):
        if self.transport is not None:
            try:
                self.transport.sendto(data, addr)
            except Exception:
                pass

    def datagram_received(self, data, addr):
        # Always inspect STUN Binding packets by USERNAME ufrag first so port
        # reuse or reconnects from the same NAT addr never route to a stale peer.
        try:
            if data and data[0] in (0, 1):
                try:
                    msg = stun.parse_message(data)
                    username = msg.attributes.get("USERNAME")
                    if username:
                        local_ufrag = username.split(":", 1)[0]
                        protocol = self.ufrag_map.get(local_ufrag)
                        if protocol is not None:
                            self.addr_map[addr] = protocol
                            protocol.datagram_received(data, addr)
                            return
                except ValueError:
                    pass

            protocol = self.addr_map.get(addr)
            if protocol is not None:
                protocol.datagram_received(data, addr)
        except Exception as exc:
            print(f"[voice] udp_mux datagram error from {addr}: {exc}", flush=True)


udp_mux = UdpMux(VOICE_PORT)


_current_candidate_ip = None


def install_udp_mux():
    async def patched_get_component_candidates(self, component, addresses, timeout=5):
        address = getattr(self, "_mux_candidate_ip", None) or _current_candidate_ip or _detect_primary_ip()
        protocol = aioice_ice.StunProtocol(self)
        transport = _MuxTransport(udp_mux, protocol, (address, udp_mux.port))
        protocol.connection_made(transport)
        udp_mux.register(self.local_username, protocol)

        protocol.local_candidate = aioice_ice.Candidate(
            foundation=aioice_ice.candidate_foundation("host", "udp", address),
            component=component,
            transport="udp",
            priority=aioice_ice.candidate_priority(component, "host"),
            host=address,
            port=udp_mux.port,
            type="host",
        )
        self._protocols.append(protocol)
        if self._transport_policy == aioice_ice.TransportPolicy.ALL:
            return [protocol.local_candidate]
        return []

    aioice_ice.Connection.get_component_candidates = patched_get_component_candidates


class Peer:
    def __init__(self, user_id, call_id, ws, pc):
        self.user_id = user_id
        self.call_id = call_id
        self.ws = ws
        self.pc = pc
        self.published = {}
        self.raw_tracks = {}
        self.desired = {}
        self.subscriptions = {}
        self.drain_tasks = {}
        self.closed = False

    async def send(self, payload):
        if self.closed or self.ws.closed:
            return
        try:
            await self.ws.send_json(payload)
        except Exception:
            pass


async def _renegotiate(peer):
    if peer.closed:
        return
    need_audio = sum(1 for (_, kind) in peer.desired.keys() if kind == "audio")
    need_video = sum(1 for (_, kind) in peer.desired.keys() if kind == "video")
    await peer.send({
        "type": "renegotiate",
        "need_audio": need_audio,
        "need_video": need_video,
    })


async def _subscribe_peer_to_track(target_peer, source_peer, track):
    if target_peer.closed or target_peer is source_peer:
        return False
    key = (source_peer.user_id, track.kind)
    if target_peer.desired.get(key) is track:
        return False
    target_peer.desired[key] = track
    return True


async def _unsubscribe_peer_from(target_peer, author_id, kind, expected_track=None):
    if target_peer.closed:
        return False
    key = (author_id, kind)
    if expected_track is not None and target_peer.desired.get(key) is not expected_track:
        return False
    had_desired = target_peer.desired.pop(key, None) is not None
    t = target_peer.subscriptions.pop(key, None)
    if t is not None:
        try:
            t.sender.replaceTrack(None)
            t.direction = "inactive"
        except Exception:
            pass
    if had_desired or t is not None:
        await target_peer.send({
            "type": "track_ended",
            "author": author_id,
            "kind": kind,
        })
        return True
    return False


async def _remove_published_track(source_peer, kind):
    track = source_peer.published.pop(kind, None)
    room = rooms.get(source_peer.call_id)
    if not room:
        return
    for other in list(room):
        if other is not source_peer:
            removed = await _unsubscribe_peer_from(other, source_peer.user_id, kind, expected_track=track)
            if removed:
                asyncio.create_task(_renegotiate(other))


async def _cleanup_peer(peer):
    if peer.closed:
        return
    peer.closed = True
    room = rooms.get(peer.call_id)
    if room is not None:
        room.discard(peer)
        remaining = list(room)
        if not room:
            rooms.pop(peer.call_id, None)
    else:
        remaining = []

    for kind in list(peer.published.keys()):
        track = peer.published.pop(kind, None)
        for other in remaining:
            removed = await _unsubscribe_peer_from(other, peer.user_id, kind, expected_track=track)
            if removed:
                asyncio.create_task(_renegotiate(other))

    for task in list(peer.drain_tasks.values()):
        task.cancel()
    peer.drain_tasks.clear()

    try:
        await asyncio.wait_for(peer.pc.close(), timeout=5.0)
    except Exception:
        pass


async def _enforce_conf_state(cid):
    room_key = f"conf:{cid}"
    room = rooms.get(room_key)
    if not room:
        return
    state = conf_states.get(cid)
    if state is None:
        for p in list(room):
            await _cleanup_peer(p)
        return

    bans = set(state.get("bans") or [])
    speakers = set(state.get("speakers") or [])
    sharer = state.get("screen_share")

    for p in list(room):
        if p.user_id in bans:
            await _cleanup_peer(p)
            continue

        if "audio" in p.published:
            if p.user_id not in speakers:
                for other in list(room):
                    if other is not p:
                        if await _unsubscribe_peer_from(other, p.user_id, "audio"):
                            asyncio.create_task(_renegotiate(other))
            else:
                for other in list(room):
                    if other is not p:
                        if await _subscribe_peer_to_track(other, p, p.published["audio"]):
                            asyncio.create_task(_renegotiate(other))

        if "video" in p.published:
            if sharer != p.user_id:
                for other in list(room):
                    if other is not p:
                        if await _unsubscribe_peer_from(other, p.user_id, "video"):
                            asyncio.create_task(_renegotiate(other))
            else:
                for other in list(room):
                    if other is not p:
                        if await _subscribe_peer_to_track(other, p, p.published["video"]):
                            asyncio.create_task(_renegotiate(other))


async def conf_state_handler(request):
    try:
        body = await request.json()
    except Exception:
        return web.json_response("Bad Request", status=400)
    if not VOICE_SECRET or body.get("key") != VOICE_SECRET:
        return web.json_response("Forbidden", status=403)
    cid = str(body.get("id"))
    data = body.get("data")
    if data is None:
        conf_states.pop(cid, None)
        conf_ss_keys.pop(cid, None)
    else:
        conf_states[cid] = data
    await _enforce_conf_state(cid)
    return web.json_response("Success", status=200)


async def conf_key_ss_handler(request):
    try:
        body = await request.json()
    except Exception:
        return web.json_response("Bad Request", status=400)
    if not VOICE_SECRET or body.get("key") != VOICE_SECRET:
        return web.json_response("Forbidden", status=403)
    cid = str(body.get("id"))
    conf_ss_keys[cid] = body.get("key_ss")
    return web.json_response("Success", status=200)


async def ping_handler(request):
    if not PING_BUDGET.allow(request.remote or "?"):
        return web.json_response("Too many requests", status=429)
    return web.json_response(
        "Success",
        status=200,
        headers={"Access-Control-Allow-Origin": "*"},
    )


async def ws_handler(request):
    global _current_candidate_ip
    ws = web.WebSocketResponse(heartbeat=25.0)
    await ws.prepare(request)
    req_host = request.headers.get("X-Forwarded-Host") or request.host
    candidate_ip = _resolve_candidate_ip(req_host)
    peer = None

    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                data = json.loads(msg.data)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue

            mtype = data.get("type")

            if mtype == "join":
                call_id = data.get("call_id")
                user_id = data.get("user_id")
                token = data.get("token")
                if call_id is None or user_id is None or not verify_token(token, user_id, call_id):
                    await ws.send_json({"type": "error", "cause": "unauthorized"})
                    await ws.close()
                    return ws

                if peer is not None:
                    await _cleanup_peer(peer)

                pc = RTCPeerConnection()
                peer = Peer(user_id, call_id, ws, pc)
                room = rooms.setdefault(call_id, set())

                # Evict any stale/zombie peer for the same user_id in this call
                for stale in [p for p in list(room) if p.user_id == user_id]:
                    await _cleanup_peer(stale)
                    try:
                        if not stale.ws.closed:
                            await stale.ws.close()
                    except Exception:
                        pass
                room = rooms.setdefault(call_id, set())

                @pc.on("track")
                def on_track(track):
                    peer.raw_tracks[track.kind] = track
                    peer.published[track.kind] = track

                    # Keep the incoming RemoteStreamTrack drained via MediaRelay
                    # even before anyone subscribes, so stale audio frames never
                    # pile up in the receiver queue while waiting for answer.
                    old_drain = peer.drain_tasks.pop(track.kind, None)
                    if old_drain is not None:
                        old_drain.cancel()

                    async def _drain_track(t):
                        proxy = relay.subscribe(t, buffered=False)
                        try:
                            while not peer.closed:
                                await proxy.recv()
                        except Exception:
                            pass

                    peer.drain_tasks[track.kind] = asyncio.create_task(_drain_track(track))

                    async def fanout():
                        if not _can_publish(call_id, peer.user_id, track.kind):
                            return
                        for other in list(rooms.get(call_id, set())):
                            if other is not peer:
                                added = await _subscribe_peer_to_track(other, peer, track)
                                if added:
                                    await _renegotiate(other)

                    asyncio.create_task(fanout())

                    @track.on("ended")
                    def on_ended():
                        task = peer.drain_tasks.pop(track.kind, None)
                        if task is not None:
                            task.cancel()
                        asyncio.create_task(_remove_published_track(peer, track.kind))

                @pc.on("connectionstatechange")
                async def on_conn_state():
                    if pc.connectionState in ("failed", "closed"):
                        await _cleanup_peer(peer)

                room.add(peer)
                for other in list(room):
                    if other is not peer:
                        for kind, track in list(other.published.items()):
                            if not _can_publish(peer.call_id, other.user_id, kind):
                                continue
                            await _subscribe_peer_to_track(peer, other, track)

                need_audio = sum(1 for (_, kind) in peer.desired.keys() if kind == "audio")
                need_video = sum(1 for (_, kind) in peer.desired.keys() if kind == "video")
                await peer.send({
                    "type": "joined",
                    "need_audio": need_audio,
                    "need_video": need_video,
                })
                continue

            if peer is None:
                continue

            if mtype == "offer":
                sdp = data.get("sdp")
                sdp_type = data.get("sdp_type", "offer")
                if not sdp or peer.closed:
                    continue
                try:
                    _current_candidate_ip = candidate_ip
                    await peer.pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=sdp_type))

                    used_transceivers = set(peer.subscriptions.values())
                    for key, track in list(peer.desired.items()):
                        if key in peer.subscriptions:
                            continue
                        _, kind = key
                        free_t = next(
                            (
                                t
                                for t in peer.pc.getTransceivers()
                                if t.kind == kind
                                and t not in used_transceivers
                                and getattr(t, "_offerDirection", None) in ("sendonly", "sendrecv")
                                and not (
                                    getattr(t.sender, "_RTCRtpSender__rtp_task", None) is not None
                                    and getattr(t.sender, "_RTCRtpSender__rtp_task", None).done()
                                )
                            ),
                            None,
                        )
                        if free_t is not None:
                            relayed = relay.subscribe(track, buffered=(kind == "audio"))
                            free_t.sender.replaceTrack(relayed)
                            free_t.direction = "sendonly"
                            peer.subscriptions[key] = free_t
                            used_transceivers.add(free_t)

                    answer = await peer.pc.createAnswer()
                    _current_candidate_ip = candidate_ip
                    await peer.pc.setLocalDescription(answer)

                    mid_map = {
                        t.mid: {"author": author_id, "kind": kind}
                        for (author_id, kind), t in peer.subscriptions.items()
                        if t.mid is not None
                    }
                    await peer.send({
                        "type": "answer",
                        "sdp": peer.pc.localDescription.sdp,
                        "sdp_type": peer.pc.localDescription.type,
                        "mid_map": mid_map,
                    })
                    await peer.send({"type": "mid_map", "map": mid_map})
                except Exception as exc:
                    print(f"[voice] offer error user={peer.user_id} call={peer.call_id}: {exc}", flush=True)
                    await peer.send({"type": "error", "cause": "offer_failed"})

            elif mtype == "answer":
                sdp = data.get("sdp")
                sdp_type = data.get("sdp_type", "answer")
                if not sdp or peer.closed:
                    continue
                if peer.pc.signalingState == "have-local-offer":
                    try:
                        await peer.pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=sdp_type))
                    except Exception as exc:
                        print(f"[voice] answer error user={peer.user_id} call={peer.call_id}: {exc}", flush=True)

            elif mtype == "ice":
                cand = data.get("candidate")
                if cand and isinstance(cand, dict) and cand.get("candidate"):
                    try:
                        ice = candidate_from_sdp(cand["candidate"].split(":", 1)[-1])
                        ice.sdpMid = cand.get("sdpMid")
                        ice.sdpMLineIndex = cand.get("sdpMLineIndex")
                        await peer.pc.addIceCandidate(ice)
                    except Exception:
                        pass

            elif mtype == "unpublish":
                kind = data.get("kind")
                if kind:
                    await _remove_published_track(peer, kind)

            elif mtype == "republish":
                kind = data.get("kind")
                track = peer.raw_tracks.get(kind) if kind else None
                if track is not None:
                    peer.published[kind] = track
                    if _can_publish(peer.call_id, peer.user_id, kind):
                        for other in list(rooms.get(peer.call_id, set())):
                            if other is not peer:
                                added = await _subscribe_peer_to_track(other, peer, track)
                                if added:
                                    await _renegotiate(other)
    finally:
        if peer is not None:
            await _cleanup_peer(peer)

    return ws


def install_dtls_fix():
    """
    OpenSSL 3.5+ enables post-quantum key exchange (X25519MLKEM768) by default,
    inflating DTLS ClientHello past 1500 bytes. aiortc's RTCDtlsTransport reads
    from the memory BIO in 1500-byte chunks, slicing a single DTLS record across
    two UDP packets so browsers drop it and DTLS never reaches 'connected'.
    Restrict curves to standard WebRTC groups and drain larger BIO chunks.
    """
    from OpenSSL import SSL
    from OpenSSL._util import lib as openssl_lib
    from aiortc import rtcdtlstransport

    orig_create_ctx = rtcdtlstransport.RTCCertificate._create_ssl_context

    def patched_create_ctx(self, srtp_profiles):
        ctx = orig_create_ctx(self, srtp_profiles)
        if hasattr(openssl_lib, "SSL_CTX_set1_curves_list"):
            try:
                openssl_lib.SSL_CTX_set1_curves_list(ctx._context, b"X25519:P-256:P-384")
            except Exception:
                pass
        return ctx

    rtcdtlstransport.RTCCertificate._create_ssl_context = patched_create_ctx

    async def patched_write_ssl(self):
        try:
            data = self._ssl.bio_read(65536)
        except SSL.Error:
            data = b""
        if data:
            await self.transport._send(data)
            self._RTCDtlsTransport__tx_bytes += len(data)
            self._RTCDtlsTransport__tx_packets += 1

    rtcdtlstransport.RTCDtlsTransport._write_ssl = patched_write_ssl


async def on_startup(_app):
    install_dtls_fix()
    install_udp_mux()
    await udp_mux.start()


async def on_shutdown(_app):
    for room in list(rooms.values()):
        for peer in list(room):
            await _cleanup_peer(peer)


def create_app():
    app = web.Application()
    app.router.add_get("/ping", ping_handler)
    app.router.add_get("/ws", ws_handler)
    app.router.add_post("/conf", conf_state_handler)
    app.router.add_post("/conf/set_key_ss", conf_key_ss_handler)
    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    return app


if __name__ == "__main__":
    print(f"voice server (WebRTC SFU) listening on :{VOICE_PORT} (TCP+UDP)")
    web.run_app(create_app(), host="0.0.0.0", port=VOICE_PORT)
