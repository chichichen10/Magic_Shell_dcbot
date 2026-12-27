"""Bridge discord.py 2.7.1's voice handshake to davey 0.2's explicit transitions."""
import asyncio
from contextlib import asynccontextmanager
import logging

import discord
from discord.gateway import DiscordVoiceWebSocket
from discord.voice_state import ConnectionFlowState, VoiceConnectionState

log = logging.getLogger(__name__)


def resident_client(channel):
    vc = getattr(getattr(channel, "guild", None), "voice_client", None)
    if (vc is not None and getattr(vc, "resident_id", None) == channel.id
            and vc.channel == channel and vc.is_connected()):
        return vc
    return None


@asynccontextmanager
async def playback_connection(channel):
    vc = resident_client(channel)
    if vc is not None:
        async with vc.audio_lock:
            if resident_client(channel) is not vc:
                raise discord.ClientException("Resident connection changed")
            yield vc
        return
    vc = await channel.connect(cls=PlaybackClient)
    try:
        yield vc
    finally:
        await vc.disconnect()


class DaveWebSocket(DiscordVoiceWebSocket):
    async def received_binary_message(self, msg):
        state = self._connection
        if msg[2] not in (self.MLS_WELCOME, self.MLS_ANNOUNCE_COMMIT_TRANSITION) or not state.dave_session:
            return await super().received_binary_message(msg)
        self.seq_ack = int.from_bytes(msg[:2], "big")
        transition = int.from_bytes(msg[3:5], "big")
        session = state.dave_session
        try:
            if msg[2] == self.MLS_WELCOME:
                session.process_welcome(msg[5:])
            elif not session.process_commit(msg[5:]):
                return
            # ID zero applies immediately, without an execute message.
            session.prepare_transition(transition, state.dave_protocol_version)
        except Exception:
            log.warning("MLS transition failed, requesting a new key package")
            await state._recover_from_invalid_commit(transition)
            return
        if transition:
            state.dave_pending_transitions[transition] = state.dave_protocol_version
            await self.send_transition_ready(transition)

    async def received_message(self, msg):
        session = self._connection.dave_session
        if session and msg["op"] == self.DAVE_PREPARE_TRANSITION:
            data = msg["d"]
            session.prepare_transition(data["transition_id"], data["protocol_version"])
        await super().received_message(msg)


class DaveState(VoiceConnectionState):
    async def _execute_transition(self, transition_id):
        if transition_id and transition_id in self.dave_pending_transitions:
            self.dave_session.execute_transition(transition_id)
        await super()._execute_transition(transition_id)

    async def _connect_websocket(self, resume):
        ws = await DaveWebSocket.from_connection_state(
            self, resume=resume, hook=self.hook, seq_ack=getattr(self.ws, "seq_ack", -1))
        self.state = ConnectionFlowState.websocket_connected
        return ws


class PlaybackClient(discord.VoiceClient):
    def create_connection_state(self):
        return DaveState(self)

    async def wait_for_playback(self, channel):
        # A completed voice handshake can precede the DAVE welcome. Until
        # then discord.py would consume the clip without encrypting its frames.
        loop = asyncio.get_running_loop()
        start = loop.time()
        while True:
            if self.channel != channel or not self.is_connected():
                raise discord.ClientException("Voice channel changed before playback")
            state = self._connection
            if not state.dave_protocol_version or state.can_encrypt:
                log.info("Greeting ready after %.2fs (DAVE v%s)", loop.time() - start,
                         state.dave_protocol_version)
                return
            if loop.time() - start >= 12:
                raise asyncio.TimeoutError("Greeting DAVE handshake timed out")
            await asyncio.sleep(0.05)
