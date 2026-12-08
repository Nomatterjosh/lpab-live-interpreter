// Resample the chosen tab's audio into 80 ms, 16 kHz mono PCM packets.
class TabCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.width = sampleRate / 16000;
    this.filled = 0;
    this.sum = 0;
    this.packet = new DataView(new ArrayBuffer(2560));
    this.index = 0;
  }

  process(inputs) {
    const channels = inputs[0];
    if (!channels.length) return true;
    for (let index = 0; index < channels[0].length; index += 1) {
      let sample = 0;
      for (const channel of channels) sample += channel[index];
      sample /= channels.length;

      // Weight each input sample across output bins, including at 44.1 kHz.
      let remaining = 1;
      while (remaining > 1e-9) {
        const amount = Math.min(remaining, this.width - this.filled);
        this.sum += sample * amount;
        this.filled += amount;
        remaining -= amount;
        if (this.filled >= this.width - 1e-9) {
          const mono = Math.max(-1, Math.min(1, this.sum / this.width));
          this.packet.setInt16(this.index * 2, Math.round(mono * 32767), true);
          this.index += 1;
          this.sum = 0;
          this.filled = 0;
          if (this.index === 1280) {
            const payload = this.packet.buffer;
            this.port.postMessage(payload, [payload]);
            this.packet = new DataView(new ArrayBuffer(2560));
            this.index = 0;
          }
        }
      }
    }
    return true;
  }
}

registerProcessor("lpab-tab-capture", TabCapture);
