// Seekable GSAP timeline for the branded short layout (see video/hf_montage.py).
// Everything is derived from the DOM / #hf-data, so it stays deterministic.
(function () {
  var data = JSON.parse(document.getElementById("hf-data").textContent);
  var dur = data.duration;
  var tl = gsap.timeline({ paused: true });
  var later = { immediateRender: false };

  // Background: slow drift of the red / white streaks + rotating octagons,
  // pulsing glow, light beams, speed lines and rising embers (seeded ? deterministic).
  var bg = document.getElementById("bg");
  var seed = 7;
  function rnd() { seed = (seed * 16807) % 2147483647; return seed / 2147483647; }
  function add(cls, parent) { var d = document.createElement("div"); d.className = cls; (parent || bg).appendChild(d); return d; }
  function reps(d) { return Math.max(0, Math.ceil(dur / d) - 1); }

  var glow = add("glow", bg);
  tl.fromTo(glow, { scale: 0.85, opacity: 0.6 }, { scale: 1.2, opacity: 1, duration: 1.4, ease: "sine.inOut", yoyo: true, repeat: Math.ceil(dur / 1.4) }, 0);

  [[1500, 1, "rgba(220,10,10,.55)", 5], [1150, -1, "rgba(255,255,255,.28)", 3]].forEach(function (o) {
    var el = add("oct", bg);
    el.style.width = el.style.height = o[0] + "px";
    el.style.margin = (-o[0] / 2) + "px 0 0 " + (-o[0] / 2) + "px";
    el.innerHTML = '<svg viewBox="0 0 100 100" width="100%" height="100%"><polygon points="30,2 70,2 98,30 98,70 70,98 30,98 2,70 2,30" fill="none" stroke="' + o[2] + '" stroke-width="' + o[3] * 0.25 + '"/></svg>';
    tl.fromTo(el, { rotation: 0 }, { rotation: o[1] * 60, duration: dur, ease: "none" }, 0);
  });

  [0, 1, 2].forEach(function (i) {
    var b = add("beam", bg);
    var d = 5 + i * 1.7;
    tl.fromTo(b, { x: -500 - i * 200 }, { x: 1700, duration: d, ease: "none", repeat: reps(d), delay: 0 }, i * 1.3);
  });

  for (var i = 0; i < 9; i++) {
    var sp = add("speed", bg);
    var d = 0.55 + rnd() * 0.5;
    sp.style.top = Math.round(80 + rnd() * 1760) + "px";
    sp.style.width = Math.round(380 + rnd() * 520) + "px";
    sp.style.opacity = (0.35 + rnd() * 0.5).toFixed(2);
    tl.fromTo(sp, { x: 0 }, { x: 2100, duration: d, ease: "power1.in", repeat: Math.ceil(dur / (d + 1.2)), repeatDelay: 0.4 + rnd() * 1.6 }, rnd() * 2);
  }

  for (var k = 0; k < 26; k++) {
    var dot = add("dot", bg);
    var sz = 6 + Math.round(rnd() * 14);
    dot.style.width = dot.style.height = sz + "px";
    dot.style.left = Math.round(rnd() * 1060) + "px";
    dot.style.top = "1940px";
    dot.style.background = rnd() > 0.35 ? "rgba(255,70,50,.85)" : "rgba(255,255,255,.8)";
    dot.style.boxShadow = "0 0 14px rgba(255,60,40,.9)";
    var dd = 5 + rnd() * 6;
    tl.fromTo(dot, { y: 0, x: 0, opacity: 0 }, { y: -2000, x: (rnd() - 0.5) * 220, opacity: 0.9, duration: dd, ease: "none", repeat: reps(dd), }, rnd() * 4);
  }

  tl.fromTo("#bg .s1", { xPercent: -10 }, { xPercent: 10, duration: dur, ease: "none" }, 0);
  tl.fromTo("#bg .s2", { xPercent: 10 }, { xPercent: -10, duration: dur, ease: "none" }, 0);

  // Brand lockup + rule slide in.
  tl.from("#lockup", { y: -60, opacity: 0, duration: 0.5, ease: "power3.out" }, 0);
  tl.from("#rule", { scaleX: 0, duration: 0.5, ease: "power3.out" }, 0.15);

  // Frame pops in once.
  tl.from("#frame-wrap", { scale: 0.9, opacity: 0, duration: 0.45, ease: "power3.out" }, 0);

  // Opening hook headline.
  if (data.hook_sec > 0 && document.getElementById("hook")) {
    tl.fromTo("#hook .txt", { scale: 0.4, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.24, ease: "back.out(1.9)" }, 0.05);
    tl.to("#hook", { opacity: 0, duration: 0.3, ease: "none" }, Math.max(0.35, data.hook_sec - 0.3));
  }

  // Infographic cards: scrim + panel pop in at `start`, leave 0.3 s before the end.
  function fmt(n, sep) {
    var s = String(n);
    return sep ? s.replace(/\B(?=(\d{3})+(?!\d))/g, sep) : s;
  }
  // Shrink a card's content until nothing sticks out of the footage frame
  // (long names / values). Layout is deterministic, so this is render-safe.
  function fitCard(el) {
    var inner = el.querySelector(".panel-in");
    var box = el.getBoundingClientRect();
    if (!inner || !box.width) return;
    var z = 1.25;
    for (var i = 0; i < 14; i++) {
      inner.style.zoom = z;
      var over = false;
      inner.querySelectorAll("*").forEach(function (n) {
        var r = n.getBoundingClientRect();
        if (r.width && (r.left < box.left + 24 || r.right > box.right - 24)) over = true;
      });
      if (inner.scrollWidth > inner.clientWidth + 1) over = true;
      if (!over) break;
      z = Math.max(0.5, z - 0.07);
    }
  }
  (data.cards || []).forEach(function (c) {
    var el = document.getElementById(c.id);
    if (!el) return;
    if (c.type !== "badge") fitCard(el);
    var end = c.start + c.duration;
    if (c.type === "badge") {
      // Status pill over the footage: fades / slides in, leaves 0.3 s before the end.
      tl.set(el, { autoAlpha: 0 }, 0);
      tl.fromTo(el, { autoAlpha: 0, y: -18 }, { autoAlpha: 1, y: 0, duration: 0.35, ease: "power2.out" }, c.start);
      tl.to(el, { autoAlpha: 0, duration: 0.3, ease: "sine.in" }, end - 0.3);
      return;
    }
    var panel = el.querySelector(".panel");
    var scrim = el.querySelector(".scrim");
    tl.set(el, { autoAlpha: 0 }, 0);
    tl.set(el, { autoAlpha: 1 }, c.start);
    // Cross-fade only (no scale/move of the full-size panel ? that read as a jerk);
    // the card content then eases in without overshoot.
    tl.fromTo(scrim, { opacity: 0 }, Object.assign({ opacity: 1, duration: 0.4, ease: "sine.inOut" }, later), c.start);
    tl.fromTo(panel, { opacity: 0 }, { opacity: 1, duration: 0.3, ease: "sine.out" }, c.start + 0.1);
    // Default immediateRender: the hidden "from" state must apply before the tween starts,
    // otherwise the element shows at full opacity, vanishes, then fades in (visible jerk).
    var pop = function (sel, delay, from) {
      var t = el.querySelectorAll(sel);
      if (t.length) tl.fromTo(t, from || { y: 24, opacity: 0 },
        { x: 0, y: 0, scale: 1, opacity: 1, duration: 0.5, ease: "power2.out", stagger: 0.14 },
        c.start + delay);
    };
    if (c.type === "profile") {
      pop(".pf-name", 0.15);
      pop(".fact", 0.35, { x: -30, opacity: 0 });
    } else if (c.type === "stat") {
      pop(".st-val", 0.15, { scale: 0.85, opacity: 0 });
      pop(".st-label", 0.45);
      var val = el.querySelector(".st-val");
      if (c.count && val) {
        var spec = c.count, o = { v: 0 };
        // Fix the width at the final number so the centred text doesn't jitter while counting.
        val.style.minWidth = val.getBoundingClientRect().width + "px";
        val.style.textAlign = "center";
        tl.fromTo(o, { v: 0 }, Object.assign({
          v: spec.to, duration: Math.min(1.3, c.duration * 0.55), ease: "power2.out",
          onUpdate: function () { val.textContent = spec.prefix + fmt(Math.round(o.v), spec.sep) + spec.suffix; },
        }, later), c.start);
      }
    } else if (c.type === "quote") {
      pop(".q-mark", 0.1, { scale: 0.7, opacity: 0 });
      pop(".q-text", 0.3);
      pop(".q-author", 0.7);
    } else if (c.type === "list") {
      pop(".ls-title", 0.15);
      pop(".ls-row", 0.35, { x: -30, opacity: 0 });
    } else if (c.type === "event") {
      pop(".ev-title", 0.15);
      pop(".ev-chip", 0.4, { x: -30, opacity: 0 });
    } else if (c.type === "result") {
      pop(".rs-win", 0.15);
      pop(".rs-method", 0.4, { scale: 0.85, opacity: 0 });
      pop(".rs-chip", 0.7, { y: 16, opacity: 0 });
      pop(".rs-lose", 0.95);
    } else if (c.type === "change") {
      pop(".ch-subject", 0.15);
      pop(".ch-label", 0.3);
      pop(".ch-before", 0.5, { x: -30, opacity: 0 });
      pop(".ch-arrow", 0.75, { x: -20, opacity: 0 });
      pop(".ch-after", 0.95, { scale: 0.85, opacity: 0 });
    } else if (c.type === "bars") {
      pop(".ls-title", 0.15);
      pop(".br-head", 0.35);
      var fills = el.querySelectorAll(".br-fill");
      if (fills.length) tl.fromTo(fills, { scaleX: 0 },
        { scaleX: 1, duration: 0.9, ease: "power2.out", stagger: 0.15 }, c.start + 0.55);
    }
    tl.to(panel, { opacity: 0, duration: 0.25, ease: "sine.in" }, end - 0.35);
    tl.to(scrim, { opacity: 0, duration: 0.35, ease: "sine.inOut" }, end - 0.35);
    tl.set(el, { autoAlpha: 0 }, end);
  });

  // Word subtitles: each word bounces in at its start time.
  document.querySelectorAll("#subs .w").forEach(function (w) {
    var start = parseFloat(w.getAttribute("data-start"));
    tl.fromTo(w.querySelector("span"), { scale: 0.35 }, Object.assign({ scale: 1, duration: 0.2, ease: "back.out(2.2)" }, later), start);
  });

  // Progress bar.
  tl.fromTo("#bar", { scaleX: 0 }, { scaleX: 1, duration: dur, ease: "none" }, 0);

  window.__timelines = window.__timelines || {};
  window.__timelines["main"] = tl;
  tl.seek(0);
})();
