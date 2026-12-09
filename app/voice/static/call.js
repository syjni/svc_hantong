import {enableOrbPlay} from './orb-play.js';

const startButton = document.querySelector('#start');
const endButton = document.querySelector('#end');
const status = document.querySelector('#status');
const caption = document.querySelector('#caption');
const clock = document.querySelector('#call-time');
const timings = document.querySelector('#timings');
const keypad = document.querySelector('#keypad');
const keys = keypad.querySelectorAll('[data-digit="1"], [data-digit="2"]');
const phone = document.querySelector('.phone');
const orb = document.querySelector('#call-orb');
const orbButton = orb.querySelector('.orb__button');
const face = orbButton.querySelector('.face');
const actions = phone.querySelector('.call-actions');
const keypadPanel = document.querySelector('#call-keypad');
const confirmation = document.querySelector('#confirm-heading');
const urgent = document.querySelector('#call-urgent');
const urgentMessage = document.querySelector('#call-urgent-message');
const receipt = document.querySelector('#call-receipt');
const settings = document.querySelector('#call-settings');
const RATE = 16000;
const BARGE_FRAMES = 4; // Four 20 ms worklet frames filter brief clicks.
const PRE_ROLL_FRAMES = 10;
const MAX_STARTUP_FRAMES = 900;
let active;

function setStatus(call, mode, message) {
  orb.dataset.mode = call.urgent ? 'urgent' : mode;
  status.classList.toggle('call__state--urgent', Boolean(call.urgent));
  const label = call.urgent ? '긴급 · 관리사무소에 인계 요청을 남겼어요' : message;
  if (status.textContent !== label) status.textContent = label;
}

function enableKeypad(enabled = false) {
  keys.forEach(key => { key.disabled = !enabled; });
  keypad.classList.toggle('is-dim', enabled);
  confirmation.hidden = !enabled;
  keypadPanel.open = false;
  if (enabled) revealLatest(confirmation);
}

// Keep the beginning of a long reply readable even at the largest text setting.
function revealLatest(element) {
  requestAnimationFrame(() => {
    if (element.hidden || !element.isConnected) return;
    const available = Math.min(innerHeight, phone.parentElement.clientHeight) - actions.offsetHeight;
    element.scrollIntoView({block: element.offsetHeight > available ? 'start' : 'nearest'});
  });
}

keypadPanel.addEventListener('toggle', () => {
  if (keypadPanel.open) keypadPanel.scrollIntoView({block: 'nearest'});
});

function showReceipt({number, smsStatus}) {
  const labels = {
    SIMULATED: '접수 문자 · 모의 발송',
    ACCEPTED: '접수 문자 · 발송 업체 접수',
    FAILED: '접수 문자 · 발송 실패',
    UNCONFIRMED: '접수 문자 · 발송 결과 미확인',
  };
  document.querySelector('#call-receipt-number').textContent = number;
  document.querySelector('#call-receipt-status').textContent = labels[smsStatus] ?? '';
  receipt.hidden = false;
  revealLatest(receipt);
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
  if (speaker === 'hantong') bubble.append(face.cloneNode(true));
  bubble.append(name, line);
  caption.append(bubble);
  const previous = bubble.previousElementSibling;
  previous?.classList.add('is-old1');
  previous?.previousElementSibling?.classList.replace('is-old1', 'is-old2');
  if (!urgent.hidden) revealLatest(urgent);
  else if (speaker === 'hantong') revealLatest(bubble);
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
  if (active !== call) return;
  const reply = call.reply;
  if (!call.listening && !call.awaitingGreeting && (!reply || reply.finished || reply.closed)) return;
  const rms = Math.sqrt(chunk.samples.reduce((sum, sample) => sum + sample * sample, 0) / chunk.samples.length);
  chunk.voiced = rms >= 0.012;
  if (call.listening) {
    forwardMic(call, chunk);
    return;
  }
  if (call.startupSpeech) {
    if (call.startupSpeech.length < MAX_STARTUP_FRAMES) call.startupSpeech.push(chunk);
    return;
  }
  rememberMic(call, chunk);
  call.bargeFrames = rms >= 0.016 ? call.bargeFrames + 1 : 0;
  if (call.bargeFrames < BARGE_FRAMES) return;
  if (reply) interruptReply(call, reply, call.preRoll);
  else call.startupSpeech = call.preRoll;
}

function rememberMic(call, chunk) {
  call.preRoll.push(chunk);
  if (call.preRoll.length > PRE_ROLL_FRAMES) call.preRoll.shift();
}

function forwardMic(call, chunk) {
  const {voiced} = chunk;
  const end = chunk.start + chunk.samples.length;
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
    rememberMic(call, chunk);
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
  enableKeypad();
  setStatus(call, 'thinking', '말씀을 확인하고 있어요.');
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
  if (reply.finished) return;
  const decoded = await call.context.decodeAudioData(audio);
  if (active !== call || reply.finished) return;
  const source = call.context.createBufferSource();
  source.buffer = decoded;
  source.connect(call.context.destination);
  const start = Math.max(call.context.currentTime + 0.025, reply.nextTime ?? 0);
  const firstSound = start + audibleOffset(decoded);
  reply.nextTime = start + decoded.duration;
  reply.firstSound ??= firstSound;
  if (!chunk.filler) reply.contentSound ??= start + audibleOffset(decoded, chunk.contentOffset ?? 0);
  setStatus(call, 'speaking', chunk.filler ? (chunk.fillerText ?? '확인할게요.') : '한통이 말하고 있어요.');
  reply.sources.add(source);
  reply.ended = new Promise(resolve => {
    source.onended = () => {
      reply.sources.delete(source);
      resolve();
    };
  });
  source.start(start);
}

function playbackMetrics(call, reply) {
  const fromSpeechEnd = target => {
    if (
      !Number.isFinite(target) || target > call.context.currentTime ||
      call.speechEnd === null || reply.dialogMs == null
    ) return null;
    const output = outputTime(call.context, target);
    return output === null ? null : Math.max(0, Math.round(output - call.speechEnd));
  };
  return {
    latencyMs: fromSpeechEnd(reply.firstSound),
    contentMs: fromSpeechEnd(reply.contentSound),
    sttMs: reply.dialogMs == null ? null : call.sttMs,
  };
}

function resumeMic(call, reply, buffered = []) {
  call.speechEnd = null;
  call.lastVoice = null;
  call.frames = null;
  call.requestedFinal = false;
  call.continuing = false;
  call.sttMs = null;
  call.bargeFrames = 0;
  call.preRoll = [];
  if (reply.closed) return;
  call.listening = true;
  enableKeypad(reply.keypad && !buffered.length);
  setStatus(call, 'listening', !buffered.length && reply.keypad ? '1번 또는 2번을 눌러도 돼요.' : '듣고 있어요. 말씀해 주세요.');
  for (const chunk of buffered) {
    if (!call.listening) break;
    forwardMic(call, chunk);
  }
}

function interruptReply(call, reply, buffered) {
  reply.finished = true;
  for (const source of reply.sources) source.stop();
  // The server reads the acknowledgement before any frames from the new turn.
  call.socket.send(JSON.stringify({type: 'interrupt', id: reply.id, ...playbackMetrics(call, reply)}));
  resumeMic(call, reply, buffered);
}

async function finishReply(call, reply, done) {
  if (reply.finished) return;
  await reply.queue;
  await reply.ended;
  if (reply.finished || active !== call || call.socket.readyState !== WebSocket.OPEN) return;
  reply.finished = true;
  const metrics = playbackMetrics(call, reply);
  if (metrics.latencyMs !== null) {
    const row = timings.insertRow();
    for (const value of [metrics.latencyMs, metrics.contentMs, metrics.sttMs, reply.dialogMs, reply.llmCalled ? '호출' : '미호출', done.ttsMs]) {
      row.insertCell().textContent = value ?? '—';
    }
  }
  call.socket.send(JSON.stringify({type: 'played', id: reply.id, ...metrics}));
  resumeMic(call, reply, call.bargeFrames ? call.preRoll : []);
}

function cleanup(call, message) {
  if (active !== call) return;
  active = null;
  clearInterval(call.timer);
  call.socket?.close();
  call.stream?.getTracks().forEach(track => track.stop());
  call.context?.close();
  const restoreFocus = document.activeElement === endButton;
  phone.dataset.phase = 'ended';
  startButton.disabled = false;
  orbButton.disabled = Boolean(call.urgent);
  endButton.disabled = true;
  phone.dataset.active = 'false';
  keypadPanel.hidden = true;
  keypadPanel.open = false;
  if (restoreFocus) startButton.focus({preventScroll: Boolean(call.urgent)});
  enableKeypad();
  setStatus(call, 'idle', message);
  if (call.urgent) revealLatest(urgent);
}

async function startCall(event) {
  if (active) return;
  resetOrb();
  const trigger = event.currentTarget;
  phone.dataset.phase = 'connecting';
  phone.parentElement.scrollTop = 0;
  window.scrollTo(0, 0);
  const call = {
    awaitingGreeting: true, listening: false, preRoll: [], bargeFrames: 0,
    frames: null, lastVoice: null, speechEnd: null, sttMs: null,
  };
  active = call;
  startButton.disabled = true;
  orbButton.disabled = true;
  urgent.hidden = true;
  receipt.hidden = true;
  clock.textContent = '00:00';
  caption.replaceChildren();
  timings.replaceChildren();
  setStatus(call, 'idle', '마이크를 준비하고 있어요.');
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
    phone.dataset.active = 'true';
    phone.dataset.phase = 'connected';
    if (document.activeElement === document.body || document.activeElement === trigger) {
      endButton.focus({preventScroll: true});
    }
    setStatus(call, 'idle', '음성 모델을 준비하고 있어요.');
    call.socket.onmessage = event => {
      if (active !== call) return;
      if (typeof event.data !== 'string') {
        const {reply, chunk} = call;
        if (reply.finished) return;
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
        keypadPanel.hidden = false;
        document.querySelector('#engine').textContent = `${message.stt} · 말 끝 기준 ${message.endpointMs}ms · 머뭇거림 ${message.hesitationMs}ms 추가`;
      }
      if (message.type === 'continueListening') {
        call.continuing = true;
        call.listening = true;
        call.lastVoice = null;
        setStatus(call, 'listening', '듣고 있어요. 계속 말씀해 주세요.');
      }
      if (message.type === 'heard') {
        call.listening = false;
        enableKeypad();
        const end = call.lastVoice === null ? null : outputTime(call.context, call.lastVoice / RATE);
        call.speechEnd = end;
        call.sttMs = end === null ? null : Math.max(0, Math.round(performance.now() - end));
        setStatus(call, 'thinking', '말씀을 확인하고 있어요.');
      }
      if (message.type === 'waiting' || message.type === 'reply') {
        if (call.reply?.id === message.id) Object.assign(call.reply, message);
        else call.reply = {...message, queue: Promise.resolve(), sources: new Set()};
        const reply = call.reply;
        if (message.type === 'reply') {
          call.awaitingGreeting = false;
          showCaption('resident', message.residentText);
          if (message.urgent) {
            call.urgent = true;
            urgentMessage.textContent = message.text;
            urgent.hidden = false;
            settings.close();
            setStatus(call, orb.dataset.mode, status.textContent);
            revealLatest(urgent);
          } else {
            showCaption('hantong', message.text);
          }
          if (message.receipt) showReceipt(message.receipt);
        }
        if (call.startupSpeech) {
          const buffered = call.startupSpeech;
          call.startupSpeech = null;
          interruptReply(call, reply, buffered);
        } else if (!reply.finished) {
          call.listening = false;
          enableKeypad();
          setStatus(call, 'thinking', '응답을 준비하고 있어요.');
        }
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
}

const resetOrb = enableOrbPlay(orbButton, phone);
startButton.addEventListener('click', startCall);
orbButton.addEventListener('click', startCall);

function submitDigit(digit) {
  const call = active;
  if (confirmation.hidden || !call?.listening || call.socket.readyState !== WebSocket.OPEN) return;
  call.listening = false;
  enableKeypad();
  setStatus(call, 'thinking', '확인하고 있어요.');
  call.socket.send(JSON.stringify({type: 'dtmf', digit}));
}

keys.forEach(key => key.addEventListener('click', () => submitDigit(key.dataset.digit)));
confirmation.querySelectorAll('[data-answer]').forEach(button => {
  button.addEventListener('click', () => submitDigit(button.dataset.answer));
});

endButton.addEventListener('click', () => {
  if (active?.listening && active.socket?.readyState === WebSocket.OPEN) {
    active.listening = false;
    enableKeypad();
    active.socket.send(JSON.stringify({type: 'end'}));
  } else if (active) {
    cleanup(active, '통화가 끝났어요.');
  }
});
