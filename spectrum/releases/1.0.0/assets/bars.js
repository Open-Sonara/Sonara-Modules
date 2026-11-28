/* Neon bars: a mirrored waveform seek bar. Sonara keeps its own accessible slider on top and handles the mouse,
   touch and keyboard; this only draws. */
(function () {
  "use strict";

  var canvas = document.querySelector("canvas");
  var ctx = canvas.getContext("2d");
  var state = {
    trackId: null,
    bars: null,
    barsFor: null,
    duration: 0,
    position: 0,
    at: performance.now(),
    playing: false,
    hover: null,
    reduced: false,
    played: "#a78bfa",
    rest: "#3a3448",
    glow: "#7c3aed",
    running: false,
  };

  function colors(theme) {
    var t = (theme && theme.tokens) || {};
    state.played = t.waveform_played || t.accent || state.played;
    state.rest = t.waveform_rest || t.surface_alt || t.border || state.rest;
    state.glow = t.glow || t.accent || state.glow;
  }

  function now() {
    if (!state.playing || state.reduced) return state.position;
    return Math.min(state.duration, state.position + (performance.now() - state.at));
  }

  // Peaks of the 160 bars Sonara sends, for as many columns as fit.
  function resample(values, count) {
    var out = new Array(count);
    for (var i = 0; i < count; i++) {
      var start = Math.floor((i * values.length) / count);
      var end = Math.max(start + 1, Math.floor(((i + 1) * values.length) / count));
      var peak = 0;
      for (var j = start; j < end && j < values.length; j++) peak = Math.max(peak, values[j]);
      out[i] = peak / 255;
    }
    return out;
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
    var step = 4 * ratio;
    var barWidth = Math.max(1, 2 * ratio);
    var count = Math.max(8, Math.floor(width / step));
    var bars = state.bars && state.barsFor === state.trackId ? resample(state.bars, count) : null;
    var middle = height / 2;
    var progress = state.duration ? now() / state.duration : 0;
    var hover = state.hover !== null && state.duration ? state.hover / state.duration : null;
    for (var i = 0; i < count; i++) {
      var value = bars ? Math.max(0.08, bars[i]) : 0.14;
      var half = value * (middle - ratio);
      var x = i * step + (step - barWidth) / 2;
      var at = (i + 0.5) / count;
      var played = at <= progress;
      ctx.shadowColor = state.glow;
      ctx.shadowBlur = played && !state.reduced ? 6 * ratio : 0;
      ctx.globalAlpha = !played && hover !== null && at <= hover ? 0.7 : 1;
      ctx.fillStyle = played ? state.played : state.rest;
      ctx.fillRect(x, middle - half, barWidth, half * 2);
    }
    ctx.globalAlpha = 1;
    ctx.shadowBlur = 0;
  }

  function frame() {
    draw();
    if (state.playing && !state.reduced) requestAnimationFrame(frame);
    else state.running = false;
  }

  function update() {
    if (state.playing && !state.reduced) {
      if (!state.running) {
        state.running = true;
        requestAnimationFrame(frame);
      }
    } else {
      draw();
    }
  }

  window.SonaraComponent.connect({
    init: function (message) {
      state.reduced = Boolean(message.reduced_motion);
      colors(message.theme);
      update();
    },
    theme: function (message) {
      colors(message.theme);
      draw();
    },
    playback: function (message) {
      var track = message.track;
      state.trackId = track ? track.id : null;
      state.duration = track ? track.duration_ms || 0 : 0;
      state.position = message.position_ms || 0;
      state.at = performance.now();
      state.playing = Boolean(message.playing) && Boolean(track);
      update();
    },
    waveform: function (message) {
      state.bars = Array.isArray(message.bars) ? message.bars : null;
      state.barsFor = message.track_id;
      draw();
    },
    pointer: function (message) {
      state.hover = typeof message.position_ms === "number" ? message.position_ms : null;
      draw();
    },
  });
  window.addEventListener("resize", draw);
  draw();
})();
