/**
 * consent.js — gestion du consentement cookies / traceurs (RGPD, recommandations CNIL)
 *
 * État actuel : ce site ne dépose AUCUN traceur tiers (pas d'outil d'audience,
 * pas de pixel, pas de cookie publicitaire). La bannière sert donc à :
 *   1. informer l'utilisateur de façon conforme ;
 *   2. enregistrer son choix pour le prouver en cas de contestation ;
 *   3. bloquer par défaut tout futur outil de mesure, qui devra passer par
 *      `PhanosConsent.onChange()` ou vérifier `PhanosConsent.granted("analytics")`.
 *
 * Aucune dépendance. Le bandeau est injecté par JS pour être mutualisé entre
 * les pages sans duplication de markup.
 */
(function () {
  "use strict";

  var STORAGE_KEY = "phanos:consent:v1";
  var TTL_DAYS = 395; // 13 mois + marge, plafond recommandé par la CNIL

  var banner = null;
  var listeners = [];
  var lastFocus = null;
  var stored = read();

  /* ------------------------------------------------------------------- store */

  function read() {
    try {
      var raw = window.localStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      var parsed = JSON.parse(raw);
      if (!parsed || typeof parsed.decidedAt !== "number") return null;
      // Un choix expire : au-delà du plafond, on le redemande.
      var age = Date.now() - parsed.decidedAt;
      if (age > TTL_DAYS * 864e5) {
        window.localStorage.removeItem(STORAGE_KEY);
        return null;
      }
      return parsed;
    } catch (err) {
      return null; // mode privé / stockage inaccessible -> on redemande
    }
  }

  function write(state) {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    } catch (err) {
      /* stockage indisponible : le choix reste valable pour la session */
    }
    stored = state;
    document.documentElement.dataset.consent = state.choice;
    listeners.forEach(function (fn) {
      try { fn(state); } catch (err) { /* un abonné ne doit pas casser les autres */ }
    });
  }

  /* ------------------------------------------------------------------ markup */

  function buildBanner() {
    var box = document.createElement("div");
    box.className = "consent";
    /* Ne pas utiliser id="consent" : la case a cocher du formulaire d'inscription
       porte deja cet id dans index.html, ce qui faisait renvoyer la case par
       getElementById("consent") et cassait les tests / l'automatisation. */
    box.id = "consent-banner";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-modal", "false");
    box.setAttribute("aria-labelledby", "consent-title");
    box.hidden = true;

    var text = document.createElement("div");
    text.className = "consent__text";

    var title = document.createElement("p");
    title.id = "consent-title";
    title.innerHTML = "<strong>Cookies et données</strong>";
    text.appendChild(title);

    var para = document.createElement("p");
    para.appendChild(
      document.createTextNode(
        "Aucun cookie publicitaire, aucun traceur tiers. Votre adresse e-mail " +
        "n’est utilisée que si vous la saisissez, avec votre accord. "
      )
    );
    var link = document.createElement("a");
    link.href = "politique-de-confidentialite.html";
    link.textContent = "Politique de confidentialité";
    para.appendChild(link);
    para.appendChild(
      document.createTextNode(" La bannière garde seulement la trace de ce choix pendant 13 mois.")
    );
    text.appendChild(para);

    var actions = document.createElement("div");
    actions.className = "consent__actions";

    var accept = document.createElement("button");
    accept.type = "button";
    accept.className = "btn btn--sm";
    accept.dataset.consent = "accept";
    accept.textContent = "Accepter";

    var reject = document.createElement("button");
    reject.type = "button";
    reject.className = "btn btn--ghost btn--sm";
    reject.dataset.consent = "reject";
    reject.textContent = "Refuser";

    actions.appendChild(accept);
    actions.appendChild(reject);

    var inner = document.createElement("div");
    inner.className = "consent__in";
    inner.appendChild(text);
    inner.appendChild(actions);
    box.appendChild(inner);

    box.addEventListener("click", function (event) {
      var target = event.target.closest("[data-consent]");
      if (!target) return;
      decide(target.dataset.consent);
    });

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && banner && !banner.hidden) {
        // Échap = refus, comme l'exigent les recommandations CNIL :
        // quitter la bannière ne doit jamais valoir acceptation.
        decide("reject");
      }
    });

    document.body.appendChild(box);
    return box;
  }

  /* ----------------------------------------------------------------- actions */

  function decide(choice) {
    if (choice !== "accept" && choice !== "reject") return;
    write({
      choice: choice,
      analytics: choice === "accept",
      decidedAt: Date.now()
    });
    hide();
  }

  function show() {
    if (!banner) banner = buildBanner();
    lastFocus = document.activeElement;
    banner.hidden = false;
    // Une frame pour laisser la transition CSS s'appliquer.
    window.requestAnimationFrame(function () {
      banner.classList.add("is-visible");
    });
    var first = banner.querySelector("[data-consent]");
    if (first) first.focus();
  }

  function hide() {
    if (!banner) return;
    banner.classList.remove("is-visible");
    window.setTimeout(function () {
      if (banner) banner.hidden = true;
    }, 400);
    if (lastFocus && typeof lastFocus.focus === "function") lastFocus.focus();
    lastFocus = null;
  }

  /* ------------------------------------------------------------------ public */

  window.PhanosConsent = {
    open: show,
    /** Choix déjà enregistré ? (null si l'utilisateur n'a jamais répondu) */
    state: function () {
      return stored ? stored.choice : null;
    },
    /** Une catégorie est-elle autorisée ? `necessary` est toujours vrai. */
    granted: function (category) {
      if (category === "necessary") return true;
      return Boolean(stored && stored[category] === true);
    },
    /** S'abonner aux changements de choix. Retourne une fonction de désabonnement. */
    onChange: function (fn) {
      listeners.push(fn);
      return function () {
        listeners = listeners.filter(function (item) {
          return item !== fn;
        });
      };
    }
  };

  /* Les liens « Réglages cookies » du pied de page rouvrent la bannière. */
  document.addEventListener("click", function (event) {
    var trigger = event.target.closest("[data-consent-open]");
    if (!trigger) return;
    event.preventDefault();
    show();
  });

  /* -------------------------------------------------------------------- boot */

  function boot() {
    if (!stored) {
      show();
    } else {
      document.documentElement.dataset.consent = stored.choice;
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
