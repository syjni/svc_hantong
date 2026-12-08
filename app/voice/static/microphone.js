class Microphone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Float32Array(320);
    this.used = 0;
  }

  process(inputs) {
    const input = inputs[0][0];
    if (!input) return true;
    for (let i = 0; i < input.length; i++) {
      if (!this.used) this.frameStart = currentFrame + i;
      this.frame[this.used++] = input[i];
      if (this.used === this.frame.length) {
        this.port.postMessage({start: this.frameStart, samples: this.frame}, [this.frame.buffer]);
        this.frame = new Float32Array(320);
        this.used = 0;
      }
    }
    return true;
  }
}

registerProcessor('hantong-microphone', Microphone);
