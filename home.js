const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
document.documentElement.classList.add("js");

/* Apparition au défilement */
const revealables = document.querySelectorAll(".reveal");
if ("IntersectionObserver" in window && !reduceMotion) {
  const io = new IntersectionObserver((entries) => {
    entries.forEach((e) => {
      if (e.isIntersecting) { e.target.classList.add("is-in"); io.unobserve(e.target); }
    });
  }, { threshold: 0.12, rootMargin: "0px 0px -6% 0px" });
  revealables.forEach((el) => io.observe(el));
} else {
  revealables.forEach((el) => el.classList.add("is-in"));
}

/* Copier une commande */
document.querySelectorAll("[data-copy]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const text = document.getElementById(btn.dataset.copy)?.textContent || "";
    try { await navigator.clipboard.writeText(text); } catch { return; }
    btn.textContent = "Copié";
    btn.classList.add("is-done");
    setTimeout(() => { btn.textContent = "Copier"; btn.classList.remove("is-done"); }, 1500);
  });
});

/* Session de démonstration : les lignes apparaissent l'une après l'autre, en boucle. */
const demoLines = Array.from(document.querySelectorAll("#demo .h-term__line"));
const DELAYS = [0, 500, 700, 900, 800, 900, 1100, 900];
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
async function playDemo() {
  if (reduceMotion) { demoLines.forEach((l) => l.classList.add("is-on")); return; }
  for (;;) {
    demoLines.forEach((l) => l.classList.remove("is-on"));
    for (let i = 0; i < demoLines.length; i++) {
      await wait(DELAYS[i] ?? 800);
      demoLines[i].classList.add("is-on");
    }
    await wait(6000);
  }
}
if (demoLines.length) playDemo();

/* Onglets avec navigation clavier (flèches, Début, Fin). */
function tabs(buttons, onSelect, keys) {
  const list = Array.from(buttons);
  const select = (tab, focus) => {
    list.forEach((t) => { t.setAttribute("aria-selected", "false"); t.tabIndex = -1; });
    tab.setAttribute("aria-selected", "true");
    tab.tabIndex = 0;
    if (focus) tab.focus();
    onSelect(tab);
  };
  list.forEach((tab, i) => {
    tab.addEventListener("click", () => select(tab, false));
    tab.addEventListener("keydown", (e) => {
      let j = null;
      if (keys.next.includes(e.key)) j = (i + 1) % list.length;
      else if (keys.prev.includes(e.key)) j = (i - 1 + list.length) % list.length;
      else if (e.key === "Home") j = 0;
      else if (e.key === "End") j = list.length - 1;
      if (j !== null) { e.preventDefault(); select(list[j], true); }
    });
  });
}
const ARROWS = { next: ["ArrowRight", "ArrowDown"], prev: ["ArrowLeft", "ArrowUp"] };

/* Phénix braille : mêmes images que dans le terminal (phenix-frames.js). */
const FRAMES = window.PHENIX || {};
const AVATAR = {
  idle:     { desc: "Au repos, il respire, cligne de l&rsquo;œil et sa queue ondule.", ms: 160 },
  thinking: { desc: "Le modèle réfléchit : il lève la tête et regarde en l&rsquo;air.", ms: 160 },
  tool:     { desc: "Pendant un outil, il bat des ailes.", ms: 110 },
  error:    { desc: "En cas d&rsquo;erreur, il dresse les ailes et tremble.", ms: 110 },
  done:     { desc: "La tâche est terminée : un grand battement, puis il se pose.", ms: 160 },
};
const stBird = document.getElementById("st-bird");
const stDesc = document.getElementById("st-desc");
const stPanel = document.getElementById("st-panel");
let stState = "tool", stIndex = 0, stTimer = null;
function stTick() {
  const seq = FRAMES[stState];
  if (!seq || !stBird) return;
  stBird.textContent = seq[stIndex % seq.length];
  stIndex++;
  if (stState === "done" && stIndex >= seq.length) { stState = "idle"; stIndex = 0; restartBird(); }
}
function restartBird() {
  clearInterval(stTimer);
  stTick();
  if (!reduceMotion) stTimer = setInterval(stTick, AVATAR[stState].ms);
}
tabs(document.querySelectorAll(".h-state"), (tab) => {
  const d = AVATAR[tab.dataset.state];
  if (!d) return;
  stPanel.setAttribute("aria-labelledby", tab.id);
  stDesc.innerHTML = d.desc;
  stState = tab.dataset.state; stIndex = 0;
  restartBird();
}, ARROWS);
restartBird();

/* Scène d'envol : le défilement pilote l'animation, lissée pour un effet de ralenti. */
const stage = document.getElementById("envol");
const stageBird = document.getElementById("stage-bird");
const words = stage ? Array.from(stage.querySelectorAll(".h-stage__w")) : [];
const canvas = document.getElementById("embers");
if (stage && stageBird) {
  const flap = FRAMES.tool || [], idle = FRAMES.idle || [];
  let target = 0, shown = 0;
  const ctx = canvas ? canvas.getContext("2d") : null;
  let embers = [];
  const resize = () => {
    if (!canvas) return;
    const r = canvas.getBoundingClientRect(), dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = r.width * dpr; canvas.height = r.height * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    embers = Array.from({ length: Math.round(r.width / 9) }, () => ({
      x: Math.random() * r.width, y: Math.random() * r.height,
      r: .6 + Math.random() * 2.2, v: .15 + Math.random() * .55, p: Math.random() * 6.28,
    }));
  };
  const progress = () => {
    const r = stage.getBoundingClientRect();
    const span = r.height - window.innerHeight;
    return Math.min(1, Math.max(0, -r.top / (span || 1)));
  };
  const onScroll = () => { target = progress(); };
  window.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("resize", () => { resize(); onScroll(); });
  resize(); onScroll();
  let t = 0;
  const frame = () => {
    t += 1;
    // Lissage exponentiel : la scène rattrape le défilement doucement (ralenti).
    shown += (target - shown) * (reduceMotion ? 1 : 0.045);
    const p = shown;
    const seq = p > 0.04 && p < 0.96 ? flap : idle;
    const speed = p > 0.04 && p < 0.96 ? 9 : 14;
    if (seq.length) stageBird.textContent = seq[Math.floor(t / speed) % seq.length];
    const ease = p * p * (3 - 2 * p);
    const x = -38 + ease * 76, y = 18 - Math.sin(p * Math.PI) * 26 - ease * 8;
    const s = 1 + Math.sin(p * Math.PI) * .45;
    stageBird.style.transform = `translate(${x}vw, ${y}vh) scale(${s}) rotate(${(-8 + p * 4) * Math.sin(p * Math.PI)}deg)`;
    words.forEach((w) => {
      const at = parseFloat(w.dataset.at), d = (p - at) / 0.22;
      const o = d < 0 ? Math.max(0, 1 + d * 4) : Math.max(0, 1 - Math.max(0, d - 0.6) * 2.5);
      w.style.opacity = (d > -0.25 ? o : 0).toFixed(3);
      w.style.transform = `translateY(${(1 - Math.min(1, Math.max(0, d + 0.25))) * 40}px)`;
    });
    if (ctx) {
      const w = canvas.clientWidth, h = canvas.clientHeight;
      ctx.clearRect(0, 0, w, h);
      embers.forEach((e) => {
        e.y -= e.v * (0.4 + Math.abs(target - shown) * 60 + p * 0.8);
        e.x += Math.sin(t / 60 + e.p) * 0.3;
        if (e.y < -10) { e.y = h + 10; e.x = Math.random() * w; }
        const a = 0.25 + 0.55 * Math.abs(Math.sin(t / 40 + e.p));
        ctx.fillStyle = `rgba(255, ${140 + Math.round(e.r * 30)}, 60, ${a})`;
        ctx.beginPath(); ctx.arc(e.x, e.y, e.r, 0, 6.283); ctx.fill();
      });
    }
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}

/* Défilement en douceur : les éléments marqués data-drift glissent plus lentement que la page. */
const drifters = Array.from(document.querySelectorAll("[data-drift]"));
if (drifters.length && !reduceMotion) {
  let cur = window.scrollY;
  const loop = () => {
    cur += (window.scrollY - cur) * 0.08;
    drifters.forEach((el) => {
      const k = parseFloat(el.dataset.drift);
      const r = el.parentElement.getBoundingClientRect();
      el.style.transform = `translate3d(0, ${(r.top + r.height / 2 - window.innerHeight / 2 + (window.scrollY - cur)) * k}px, 0)`;
    });
    requestAnimationFrame(loop);
  };
  requestAnimationFrame(loop);
}

/* Installation */
const INSTALL = {
  uv:   { cmd: "uv tool install phanos-cli", desc: "Recommandé : uv installe Phanos dans un environnement isolé, en quelques secondes." },
  pipx: { cmd: "pipx install phanos-cli",    desc: "Si vous utilisez déjà pipx : même résultat, un environnement isolé et la commande <code>phanos</code> dans le PATH." },
  bin:  { cmd: "gh release download --repo TheShellMaster/phanos --pattern 'phanos-linux-*'", desc: "Sans Python : téléchargez le binaire de votre système depuis la <a class=\"h-link\" href=\"https://github.com/TheShellMaster/phanos/releases/latest\" rel=\"noopener\">dernière version</a>, rendez-le exécutable et placez-le dans le PATH." },
};
const inCmd = document.getElementById("in-cmd");
const inDesc = document.getElementById("in-desc");
const inPanel = document.getElementById("in-panel");
tabs(document.querySelectorAll(".h-tabs button"), (tab) => {
  const d = INSTALL[tab.dataset.method];
  if (!d) return;
  inPanel.setAttribute("aria-labelledby", tab.id);
  inCmd.textContent = d.cmd;
  inDesc.innerHTML = d.desc;
}, ARROWS);
