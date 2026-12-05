globalThis.window = {};

globalThis.AudioContext = class {
  createGain() {
    const gain = { value: 1 };
    return { connect: (target: unknown) => target, gain };
  }
  createAnalyser() {
    return { fftSize: 0, smoothingTimeConstant: 0, connect: () => {} };
  }
};
