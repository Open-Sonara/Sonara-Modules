/* Spectrum: frequency bars that move with the music (Now Playing and the full-screen player). */
(function () {
  "use strict";

  var BANDS = 64;
  var canvas = document.querySelector("canvas");
  var ctx = canvas.getContext("2d");
  var shown = new Float32Array(BANDS);
  var target = new Float32Array(BANDS);
  var state = {
    playing: false,
    reduced: false,
    lastData: 0,
    lastDraw: 0,
    running: false,
    low: "#a78bfa",
    high: "#7c3aed",
  };

  function colors(theme) {
    var t = (theme && theme.tokens) || {};
    state.low = t.accent || state.low;
    state.high = t.glow || t.focus || t.accent || state.high;
  }

  function draw() {
    var ratio = window.devicePixelRatio || 1;
    var width = Math.max(1, Math.round(canvas.clientWidth * ratio));
    var height = Math.max(1, Math.round(canvas.clientHeight * ratio));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    ctx.clearRect(0, 0, width, height);
    var count = Math.max(8, Math.min(BANDS, Math.floor(width / (6 * ratio))));
    var step = width / count;
    var barWidth = Math.max(1, step * 0.62);
    var gradient = ctx.createLinearGradient(0, height, 0, 0);
    gradient.addColorStop(0, state.low);
    gradient.addColorStop(1, state.high);
    ctx.fillStyle = gradient;
    ctx.shadowColor = state.high;
    ctx.shadowBlur = state.reduced ? 0 : 8 * ratio;
    for (var i = 0; i < count; i++) {
      // each column takes the loudest of the bands it covers
      var from = Math.floor((i * BANDS) / count);
      var to = Math.max(from + 1, Math.floor(((i + 1) * BANDS) / count));
      var value = 0;
      for (var j = from; j < to; j++) value = Math.max(value, shown[j]);
      var bar = Math.max(2 * ratio, value * (height - 4 * ratio));
      var x = i * step + (step - barWidth) / 2;
      var radius = Math.min(barWidth / 2, 3 * ratio);
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(x, height - bar, barWidth, bar, [radius, radius, 0, 0]);
      else ctx.rect(x, height - bar, barWidth, bar);
      ctx.fill();
    }
    ctx.shadowBlur = 0;
  }

  function settle() {
    var moving = false;
    var silent = performance.now() - state.lastData > 250;
    for (var i = 0; i < BANDS; i++) {
      if (silent || !state.playing) target[i] *= 0.9; // fall back when the music stops
      var next = shown[i] + (target[i] - shown[i]) * 0.35;
      if (Math.abs(next - shown[i]) > 0.001) moving = true;
      shown[i] = next;
    }
    return moving;
  }

  function frame() {
    var moving = settle();
    draw();
    if (moving || state.playing) requestAnimationFrame(frame);
    else state.running = false;
  }

  function start() {
    if (state.reduced) return;
    if (!state.running) {
      state.running = true;
      requestAnimationFrame(frame);
    }
  }

  window.SonaraComponent.connect({
    init: function (message) {
      state.reduced = Boolean(message.reduced_motion);
      colors(message.theme);
      draw();
    },
    theme: function (message) {
      colors(message.theme);
      draw();
    },
    playback: function (message) {
      state.playing = Boolean(message.playing) && Boolean(message.track);
      if (state.playing) start();
      else if (state.reduced) {
        shown.fill(0);
        draw();
      }
    },
    spectrum: function (message) {
      var bins = message.bins || [];
      for (var i = 0; i < BANDS; i++) target[i] = (bins[i] || 0) / 255;
      state.lastData = performance.now();
      if (state.reduced) {
        // calm updates, at most twice a second, without movement in between
        if (state.lastData - state.lastDraw > 500) {
          shown.set(target);
          state.lastDraw = state.lastData;
          draw();
        }
        return;
      }
      start();
    },
  });
  window.addEventListener("resize", draw);
  draw();
})();
