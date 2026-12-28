import os

from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket
from fastapi.responses import HTMLResponse

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import LLMRunFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.serializers.protobuf import ProtobufFrameSerializer
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.services.deepgram.stt import DeepgramSTTService
from pipecat.services.assemblyai.stt import AssemblyAISTTService, AssemblyAISTTSettings
from pipecat.services.groq.llm import GroqLLMService
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.workers.runner import WorkerRunner

load_dotenv(override=True)

app = FastAPI()


async def run_bot(websocket: WebSocket):
    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=16000,
            audio_out_sample_rate=16000,
            add_wav_header=False,
            serializer=ProtobufFrameSerializer(),
        ),
    )

    stt = AssemblyAISTTService(api_key=os.environ["ASSEMBLYAI_API_KEY"],
    settings=AssemblyAISTTService.Settings(model="assemblyai-stt-3-7-realtime-agent"))
    llm = GroqLLMService(
        api_key=os.environ["GROQ_API_KEY"],
        settings=GroqLLMService.Settings(
            model="openai/gpt-oss-20b",
            system_instruction="You are a friendly voice assistant. Keep your spoken answers brief and conversational.",
        ),
    )
    tts = CartesiaTTSService(
        api_key=os.environ["CARTESIA_API_KEY"],
        settings=CartesiaTTSService.Settings(
            voice=os.getenv(
                "CARTESIA_VOICE_ID",
                "86e30c1d-714b-4074-a1f2-1cb6b552fb49",
            ),
        ),
    )

    context = LLMContext()
    user, assistant = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()),
    )
    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            user,
            llm,
            tts,
            transport.output(),
            assistant,
        ]
    )

    worker = PipelineWorker(
        pipeline,
        idle_timeout_secs=100,
    )
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)

    @worker.rtvi.event_handler("on_client_ready")
    async def on_client_ready(rtvi):
        context.add_message(
            {"role": "developer", "content": "Introduce yourself in one short sentence."}
        )
        await worker.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, websocket):
        await runner.cancel()

    await runner.run()


HTML = """<!doctype html>
<html>
<body style="font-family:sans-serif;padding:2rem">
  <h3>Pipecat FastAPI WebSocket</h3>
  <button id="btn">Connect</button>
  <span id="status">Idle</span>
  <script type="module">
    import { PipecatClient } from "https://esm.sh/@pipecat-ai/client-js";
    import { WebSocketTransport, ProtobufFrameSerializer } from "https://esm.sh/@pipecat-ai/websocket-transport";

    const btn = document.getElementById("btn");
    const status = document.getElementById("status");
    const proto = location.protocol === "https:" ? "wss" : "ws";
    let client = null;

    btn.onclick = async () => {
      if (client) {
        await client.disconnect();
        client = null;
        btn.textContent = "Connect";
        status.textContent = "Disconnected";
        return;
      }
      status.textContent = "Connecting...";
      client = new PipecatClient({
        transport: new WebSocketTransport({
          serializer: new ProtobufFrameSerializer(),
          recorderSampleRate: 16000,
          playerSampleRate: 16000,
        }),
        enableMic: true,
        callbacks: {
          onBotReady: () => { status.textContent = "Connected (speak now)"; },
          onDisconnected: () => { status.textContent = "Disconnected"; btn.textContent = "Connect"; client = null; },
        },
      });
      await client.connect({ wsUrl: `${proto}://${location.host}/ws` });
      btn.textContent = "Disconnect";
    };
  </script>
</body>
</html>"""


@app.get("/")
async def index():
    return HTMLResponse(HTML)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    await run_bot(websocket)
