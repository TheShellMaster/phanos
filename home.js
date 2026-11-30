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

/* Avatar */
const AVATAR = {
  dort:    { img: "assets/img/cli-dort.png",    alt: "Le phénix braille dort",              desc: "Au repos, il dort. Les zzz flottent, le souffle est lent." },
  reveil:  { img: "assets/img/cli-reveil.png",  alt: "Le phénix braille se réveille",       desc: "Vous écrivez : il s&rsquo;éveille, l&rsquo;œil s&rsquo;ouvre et le corps se redresse." },
  regarde: { img: "assets/img/cli-regarde.png", alt: "Le phénix braille regarde autour de lui", desc: "Le modèle réfléchit : la tête tourne, l&rsquo;œil suit un point invisible." },
  bat:     { img: "assets/img/cli-bat.png",     alt: "Le phénix braille bat des ailes",     desc: "Pendant un outil, il bat des ailes à un rythme soutenu." },
  hurle:   { img: "assets/img/cli-hurle.png",   alt: "Le phénix braille pousse un cri",     desc: "En cas d&rsquo;erreur, il crie : une onde de choc et un tremblement." },
  vole:    { img: "assets/img/cli-vole.png",    alt: "Le phénix braille s'envole",          desc: "La tâche est terminée : il s&rsquo;envole vers une cible au hasard." },
};
const stImg = document.getElementById("st-img");
const stDesc = document.getElementById("st-desc");
const stPanel = document.getElementById("st-panel");
tabs(document.querySelectorAll(".h-state"), (tab) => {
  const d = AVATAR[tab.dataset.state];
  if (!d || !stImg) return;
  stPanel.setAttribute("aria-labelledby", tab.id);
  stDesc.innerHTML = d.desc;
  if (reduceMotion) { stImg.src = d.img; stImg.alt = d.alt; return; }
  stImg.classList.add("is-loading");
  const next = new Image();
  next.onload = () => { stImg.src = d.img; stImg.alt = d.alt; stImg.classList.remove("is-loading"); };
  next.src = d.img;
}, ARROWS);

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
