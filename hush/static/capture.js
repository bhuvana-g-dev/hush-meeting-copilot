// Capture the audio of a browser tab (the Google Meet tab) as 16 kHz PCM blocks.

export class CaptureError extends Error {}

/**
 * Ask the user to pick a tab and stream its audio.
 *
 * Call this straight from a click handler: the AudioContext must be created during the click,
 * or the browser leaves it suspended.
 *
 * @param {(block: ArrayBuffer) => void} onBlock  receives 100 ms of 16-bit PCM
 * @param {() => void} onEnded                    called when the user stops sharing
 * @returns {Promise<{stop: () => void}>}
 */
export async function captureTabAudio(onBlock, onEnded) {
  const context = new AudioContext({ sampleRate: 16000 });
  let stream;
  try {
    // Chrome has no audio-only capture, so a video track comes with it. Keep it at one frame
    // per second: stopping it would end the share and, with it, the audio.
    // Voice processing must be off. The tab is also playing this audio, so echo cancellation
    // treats it as echo and removes it, and noise suppression removes much of the rest.
    stream = await navigator.mediaDevices.getDisplayMedia({
      video: { frameRate: 1 },
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
      selfBrowserSurface: "exclude",
    });
  } catch (error) {
    await context.close();
    if (error.name === "NotAllowedError") throw new CaptureError("Sharing was cancelled.");
    throw error;
  }

  const [audioTrack] = stream.getAudioTracks();
  const stop = () => {
    stream.getTracks().forEach((track) => track.stop());
    context.close().catch(() => {});
  };
  if (!audioTrack) {
    stop();
    throw new CaptureError('No audio was shared. Choose a tab and tick "Also share tab audio".');
  }

  await context.audioWorklet.addModule("/pcm-worklet.js");
  const source = context.createMediaStreamSource(new MediaStream([audioTrack]));
  const worklet = new AudioWorkletNode(context, "pcm-capture");
  worklet.port.onmessage = (event) => onBlock(event.data);
  // A silent path to the speakers keeps the worklet running without playing anything twice.
  const silent = context.createGain();
  silent.gain.value = 0;
  source.connect(worklet).connect(silent).connect(context.destination);

  stream.getTracks().forEach((track) => track.addEventListener("ended", onEnded, { once: true }));
  return { stop };
}
