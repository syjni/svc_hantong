const startButton = document.querySelector('#start');
const endButton = document.querySelector('#end');
const status = document.querySelector('#status');
const caption = document.querySelector('#caption');
const clock = document.querySelector('#call-time');
const timings = document.querySelector('#timings');
const keypad = document.querySelector('#keypad');
const keys = keypad.querySelectorAll('[data-digit]');
const RATE = 16000;
let active;

function enableKeypad(enabled = false) {
  keys.forEach(key => { key.disabled = !enabled; });
}

function showCaption(speaker, text) {
  if (!text) return;
  caption.querySelector('.caption-empty')?.remove();
  const bubble = document.createElement('article');
  bubble.className = 'speech-bubble';
  bubble.dataset.speaker = speaker;
  const name = document.createElement('strong');
  name.textContent = speaker === 'resident' ? '입주민' : '한통';
  const line = document.createElement('p');
  line.textContent = text;
  bubble.append(name, line);
  caption.append(bubble);
  const viewport = caption.getBoundingClientRect();
  const message = bubble.getBoundingClientRect();
  if (message.height > caption.clientHeight - 12) {
    caption.scrollTop += message.top - viewport.top - 6;
  } else {
    caption.scrollTop += Math.max(0, message.bottom - viewport.bottom + 6);
  }
}

function updateClock(call) {
  const seconds = Math.floor((performance.now() - call.connectedAt) / 1000);
  const minutes = String(Math.floor(seconds / 60)).padStart(2, '0');
  clock.textContent = `${minutes}:${String(seconds % 60).padStart(2, '0')}`;
}

function pcmChunk(samples) {
  const encoded = new DataView(new ArrayBuffer(samples.length * 2));
  samples.forEach((sample, i) => encoded.setInt16(i * 2, Math.max(-1, Math.min(1, sample)) * 32767, true));
  return encoded.buffer;
}

function encodeWav(chunks) {
  const samples = chunks.reduce((count, chunk) => count + chunk.samples.length, 0);
  const wav = new DataView(new ArrayBuffer(44 + samples * 2));
  const ascii = (offset, s) => [...s].forEach((c, i) => wav.setUint8(offset + i, c.charCodeAt(0)));
  ascii(0, 'RIFF'); wav.setUint32(4, 36 + samples * 2, true);
  ascii(8, 'WAVE'); ascii(12, 'fmt '); wav.setUint32(16, 16, true);
  wav.setUint16(20, 1, true); wav.setUint16(22, 1, true); wav.setUint32(24, RATE, true);
  wav.setUint32(28, RATE * 2, true); wav.setUint16(32, 2, true); wav.setUint16(34, 16, true);
  ascii(36, 'data'); wav.setUint32(40, samples * 2, true);
  let offset = 44;
  for (const chunk of chunks) {
    for (const sample of chunk.samples) {
      wav.setInt16(offset, Math.max(-1, Math.min(1, sample)) * 32767, true);
      offset += 2;
    }
  }
  return wav.buffer;
}

function receiveMic(call, chunk) {
  if (!call.listening || active !== call) return;
  const end = chunk.start + chunk.samples.length;
  const rms = Math.sqrt(chunk.samples.reduce((sum, sample) => sum + sample * sample, 0) / chunk.samples.length);
  const voiced = rms >= 0.012;
  if (call.streaming) {
    if (voiced) {
      call.lastVoice = end;
      call.requestedFinal = false;
    }
    call.socket.send(pcmChunk(chunk.samples));
    if (!call.requestedFinal && call.lastVoice !== null && end - call.lastVoice >= RATE * (call.endpointMs + 350) / 1000) {
      call.requestedFinal = true;
      call.socket.send(JSON.stringify({type: 'finalize'}));
    }
    return;
  }
  if (!call.frames) {
    call.preRoll.push(chunk);
    if (call.preRoll.length > 10) call.preRoll.shift();
    if (!voiced) return;
    if (call.continuing) {
      call.continuing = false;
      call.socket.send(JSON.stringify({type: 'speech'}));
    }
    call.frames = call.preRoll;
    call.preRoll = [];
    call.voicedFrames = 0;
  } else {
    call.frames.push(chunk);
  }
  if (voiced) {
    call.lastVoice = end;
    call.voicedFrames += chunk.samples.length;
  }
  const full = end - call.frames[0].start >= RATE * 18;
  if (!full && end - call.lastVoice < RATE * call.endpointMs / 1000) return;
  const frames = call.frames;
  call.frames = null;
  if (call.voicedFrames < RATE * 0.06) return;

  call.listening = false;
  status.textContent = '말씀을 확인하고 있어요.';
  call.socket.send(encodeWav(frames));
}

function audibleOffset(buffer, from = 0) {
  const waveform = buffer.getChannelData(0);
  const index = Math.round(from * buffer.sampleRate);
  const first = waveform.subarray(index).findIndex(sample => Math.abs(sample) >= 0.015);
  return (index + Math.max(0, first)) / buffer.sampleRate;
}

function outputTime(context, scheduled) {
  const rendered = context.getOutputTimestamp?.();
  if (!rendered || rendered.performanceTime <= 0) return null;
  return rendered.performanceTime + (scheduled - rendered.contextTime) * 1000;
}

async function queueAudio(call, reply, chunk, audio) {
  const decoded = await call.context.decodeAudioData(audio);
  if (active !== call) return;
  const source = call.context.createBufferSource();
  source.buffer = decoded;
  source.connect(call.context.destination);
  const start = Math.max(call.context.currentTime + 0.025, reply.nextTime ?? 0);
  const firstSound = start + audibleOffset(decoded);
  reply.nextTime = start + decoded.duration;
  reply.firstSound ??= firstSound;
  if (!chunk.filler) reply.contentSound ??= start + audibleOffset(decoded, chunk.contentOffset ?? 0);
  if (!chunk.filler && !reply.captioned) {
    showCaption('hantong', reply.text);
    reply.captioned = true;
  }
  status.textContent = chunk.filler ? (chunk.fillerText ?? '확인할게요.') : '한통이 말하고 있어요.';
  reply.ended = new Promise(resolve => { source.onended = resolve; });
  source.start(start);
}

async function finishReply(call, reply, done) {
  await reply.queue;
  await reply.ended;
  if (active !== call || call.socket.readyState !== WebSocket.OPEN) return;
  const fromSpeechEnd = target => {
    if (!Number.isFinite(target) || call.speechEnd === null || reply.dialogMs === null) return null;
    const output = outputTime(call.context, target);
    return output === null ? null : Math.max(0, Math.round(output - call.speechEnd));
  };
  const latencyMs = fromSpeechEnd(reply.firstSound);
  const contentMs = fromSpeechEnd(reply.contentSound);
  const sttMs = reply.dialogMs === null ? null : call.sttMs;
  if (latencyMs !== null) {
    const row = document.createElement('li');
    row.textContent = `첫 소리 ${latencyMs}ms · 본답 ${contentMs}ms · STT 확정 ${sttMs}ms · 상태기계/LLM ${reply.dialogMs}ms · LLM ${reply.llmCalled ? '호출' : '미호출'} · TTS 첫 바이트 ${done.ttsMs}ms`;
    timings.append(row);
  }
  call.socket.send(JSON.stringify({type: 'played', id: reply.id, latencyMs, contentMs, sttMs}));
  call.speechEnd = null;
  call.lastVoice = null;
  call.requestedFinal = false;
  call.continuing = false;
  call.sttMs = null;
  if (!reply.closed) {
    call.listening = true;
    enableKeypad(reply.keypad);
    status.textContent = '듣고 있어요. 말씀해 주세요.';
  }
}

function cleanup(call, message) {
  if (active !== call) return;
  active = null;
  clearInterval(call.timer);
  call.socket?.close();
  call.stream?.getTracks().forEach(track => track.stop());
  call.context?.close();
  startButton.disabled = false;
  endButton.disabled = true;
  enableKeypad();
  status.textContent = message;
}

startButton.addEventListener('click', async () => {
  const call = {listening: false, preRoll: [], frames: null, lastVoice: null, speechEnd: null, sttMs: null};
  active = call;
  startButton.disabled = true;
  clock.textContent = '00:00';
  caption.replaceChildren();
  timings.replaceChildren();
  status.textContent = '마이크를 준비하고 있어요.';
  try {
    call.context = new AudioContext({sampleRate: RATE});
    await call.context.resume();
    call.stream = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true}});
    await call.context.audioWorklet.addModule('/call/static/microphone.js');
    const microphone = new AudioWorkletNode(call.context, 'hantong-microphone');
    call.context.createMediaStreamSource(call.stream).connect(microphone);
    microphone.connect(call.context.destination);
    microphone.port.onmessage = event => receiveMic(call, event.data);
    const url = new URL('/call/ws', location.href);
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    call.socket = new WebSocket(url);
    call.socket.binaryType = 'arraybuffer';
    endButton.disabled = false;
    status.textContent = '음성 모델을 준비하고 있어요.';
    call.socket.onmessage = event => {
      if (typeof event.data !== 'string') {
        const {reply, chunk} = call;
        reply.queue = reply.queue.then(() => queueAudio(call, reply, chunk, event.data));
        reply.queue.catch(() => cleanup(call, '응답을 재생하지 못했어요.'));
        return;
      }
      const message = JSON.parse(event.data);
      if (message.type === 'ready') {
        call.streaming = message.streaming;
        call.endpointMs = message.endpointMs;
        call.connectedAt = performance.now();
        call.timer = setInterval(() => updateClock(call), 250);
        document.querySelector('#engine').textContent = `${message.stt} · 말 끝 기준 ${message.endpointMs}ms · 머뭇거림 ${message.hesitationMs}ms 추가`;
      }
      if (message.type === 'continueListening') {
        call.continuing = true;
        call.listening = true;
        call.lastVoice = null;
        status.textContent = '듣고 있어요. 계속 말씀해 주세요.';
      }
      if (message.type === 'heard') {
        call.listening = false;
        enableKeypad();
        const end = call.lastVoice === null ? null : outputTime(call.context, call.lastVoice / RATE);
        call.speechEnd = end;
        call.sttMs = end === null ? null : Math.max(0, Math.round(performance.now() - end));
        status.textContent = '말씀을 확인하고 있어요.';
      }
      if (message.type === 'waiting' || message.type === 'reply') {
        call.listening = false;
        enableKeypad();
        if (message.type === 'reply') showCaption('resident', message.residentText);
        if (call.reply?.id === message.id) Object.assign(call.reply, message);
        else call.reply = {...message, queue: Promise.resolve()};
      }
      if (message.type === 'chunk') call.chunk = message;
      if (message.type === 'done') {
        finishReply(call, call.reply, message).catch(() => cleanup(call, '응답을 재생하지 못했어요.'));
      }
      if (message.type === 'error') cleanup(call, message.text);
    };
    call.socket.onclose = event => cleanup(call, event.wasClean ? '통화가 끝났어요.' : '통화 연결이 끊겼어요.');
  } catch {
    cleanup(call, '마이크를 열 수 없어요. 브라우저에서 마이크 권한을 확인해 주세요.');
  }
});

keys.forEach(key => key.addEventListener('click', () => {
  const call = active;
  if (key.disabled || !call?.listening || call.socket.readyState !== WebSocket.OPEN) return;
  call.listening = false;
  enableKeypad();
  call.socket.send(JSON.stringify({type: 'dtmf', digit: key.dataset.digit}));
}));

endButton.addEventListener('click', () => {
  if (active?.listening && active.socket?.readyState === WebSocket.OPEN) {
    active.listening = false;
    active.socket.send(JSON.stringify({type: 'end'}));
  } else if (active) {
    cleanup(active, '통화가 끝났어요.');
  }
});
