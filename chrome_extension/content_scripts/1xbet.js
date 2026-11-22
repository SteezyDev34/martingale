// Content Script 1xBet — injecté dans toutes les pages 1xBet
// Expose window._martingale avec toutes les actions DOM
// Pousse les changements de score automatiquement via MutationObserver

(function () {
  'use strict';
  console.log('[1xBet] Début script');
  try {

  // ─── Sélecteurs DOM 1xBet (mobile_site / new_site) ──────────────────────────

  const SEL = {
    // Score jeu en cours (ex: "30:15")
    score: {
      mobile: '.scoreboard-scores__item--team-1, .scoreboard-scores__item--team-2',
      new: '.c-scoreboard-score__point',     // à confirmer sur new_site
    },
    // Set actuel (numéro) — port de GetSetActuel.py (config.classes['set_container']['mobile_site'])
    set_heading: '.scoreboard-timer, .c-scoreboard-score__heading',
    // Jeu actuel (par set) — rows joueurs
    jeu_rows: '.c-scoreboard-player-score__row',
    jeu_cell: '.c-scoreboard-player-score__cell',
    // Betslip (coupon rapide mobile_site — vérifié en conditions réelles le 2026-08-25)
    betslip_header: '.quick-coupon-header, .sb-betslip-header',
    betslip_delete: '.quick-coupon-events-card__remove, .sb-betslip-item-v2__delete',
    betslip_input: '.ui-number-input__field, .sb-bet-slip-loader__input input',
    betslip_confirm: '.quick-coupon-put-bet-button, .sb-place-bet',
    betslip_cote: '.quick-coupon-events-card-coefs__new, .sb-betslip-item-v2__coef',
    betslip_result_win: '.ui-notification-alert--status-success, .c-bet-place__message--win',
    betslip_result_lose: '.ui-notification-alert--status-error, .c-bet-place__message--lose',
    // Marché (onglets jeu en cours)
    market_tabs: '.c-tab-switcher-item, .period_select',
    market_bets: '.o-bet-box-list__item',
    market_bet_title: '.c-bet-box__market',
    market_bet_odd: '.c-bet-box__bet',
    // Joueurs
    player_names: '.scoreboard-intro__team, .c-scoreboard-player__name, .c-participant__name',
    // État jeu (en cours / terminé)
    game_active: '.scoreboard-scores, .c-scoreboard-score',
    game_timer: '.c-scoreboard-timer, .scoreboard-timer',
  };

  // ─── Utilitaires ──────────────────────────────────────────────────────────

  function qs(sel, root = document) { return root.querySelector(sel); }
  function qsa(sel, root = document) { return Array.from(root.querySelectorAll(sel)); }

  function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

  // Identité de match tolérante : l'URL live 1xBet change parfois d'elle-même (l'ID
  // numérique d'événement se renouvelle en cours de match) sans changer de match réel.
  // On compare le slug (noms d'équipes) plutôt que l'URL exacte pour détecter une vraie
  // navigation involontaire (incident du 2026-08-25) sans faux positif sur ce cas normal.
  function matchSlug(url) {
    try {
      const last = url.split('?')[0].split('/').filter(Boolean).pop() || '';
      return last.replace(/^\d+-/, '');
    } catch (e) {
      return url;
    }
  }

  async function waitFor(sel, timeout = 5000, root = document) {
    const start = Date.now();
    while (Date.now() - start < timeout) {
      const el = qs(sel, root);
      if (el) return el;
      await sleep(100);
    }
    return null;
  }

  // Comme waitFor, mais pour un sélecteur multi-classes (ex: "A, B") où plusieurs
  // variantes du même bouton peuvent coexister dans le DOM (un mode caché, l'autre
  // actif) -- querySelector prend le premier par ordre DOM sans égard à la visibilité,
  // ce qui peut cliquer un bouton inactif (incident 2026-11-02 : confirm_button trouvé
  // via '.quick-coupon-put-bet-button, .sb-place-bet' mais ciblait vraisemblablement le
  // mauvais mode du bet slip, menant à un appel malformé côté 1xBet -- 405 sur
  // LiveBet/Secure/MakeBetWeb). offsetParent (même idiome que loadCouponCode ci-dessus)
  // repli sur le 1er match si aucun n'est visible, plutôt que de renvoyer null.
  async function waitForVisible(sel, timeout = 5000, root = document) {
    const start = Date.now();
    let lastSeen = null;
    while (Date.now() - start < timeout) {
      const candidates = qsa(sel, root);
      const visible = candidates.find(el => el.offsetParent);
      if (visible) return visible;
      if (candidates.length) lastSeen = candidates[0];
      await sleep(100);
    }
    // Timeout écoulé sans qu'aucun match ne devienne visible : on se rabat sur le
    // premier match vu (comportement précédent) plutôt que d'échouer "introuvable"
    // alors qu'un élément existe (juste caché pour une raison non anticipée).
    return lastSeen;
  }

  function readScore() {
    // mobile_site : deux éléments séparés
    const mob1 = qs('.scoreboard-scores__item--team-1');
    const mob2 = qs('.scoreboard-scores__item--team-2');
    if (mob1 && mob2) {
      const s = (mob1.textContent.trim() + ':' + mob2.textContent.trim()).toUpperCase();
      if (s !== ':') return s;
    }
    // new_site / old_site : points dans .c-scoreboard-score__point
    const pts = qsa('.c-scoreboard-score__point');
    if (pts.length >= 2) return (pts[0].textContent.trim() + ':' + pts[1].textContent.trim()).toUpperCase();
    return null;
  }

  function readSet() {
    const el = qs(SEL.set_heading);
    if (!el) return null;
    // Port de GetSetActuel.py : premier "mot" du texte ("1er set" / "2ème set"), on ne
    // garde que les chiffres pour obtenir un set_actuel numérique propre.
    const firstWord = el.textContent.trim().split(' ')[0] || '';
    const digits = firstWord.replace(/[^0-9]/g, '');
    return digits || null;
  }

  function readJeu() {
    // Port de GetJeuActuel.py (mobile_site) : config.classes['jeu_container'] renvoie
    // PLUSIEURS colonnes .scoreboard-periods-column__body — l'index 0 est la colonne des
    // libellés joueurs ("Et1"/"Et2"), l'index N (N = numéro du set) est la colonne des
    // scores de jeu de ce set, avec 2 cellules .scoreboard-periods-column__td (joueur 1/2).
    const bodies = qsa('.scoreboard-periods-column__body');
    const setNum = parseInt(readSet() || '1', 10);
    const target = bodies[setNum];
    if (!target) return null;
    const cells = qsa('.scoreboard-periods-column__td', target);
    if (cells.length < 2) return null;
    const j1 = parseInt(cells[0].textContent.trim(), 10);
    const j2 = parseInt(cells[1].textContent.trim(), 10);
    if (Number.isNaN(j1) || Number.isNaN(j2)) return null;
    return { jeu1: j1, jeu2: j2, col: setNum };
  }

  // ─── API exposée à service_worker via chrome.scripting.executeScript ────────

  window._martingale = {

    async getState() {
      // Le scoreboard de la page (SPA) se démonte/remonte parfois brièvement lors des
      // rafraîchissements internes 1xBet (changement d'ID d'événement pour le même
      // match) — on tolère ça avec quelques ré-essais courts avant de renvoyer vide,
      // plutôt qu'un faux négatif immédiat (observé en conditions réelles le 2026-08-25).
      const SCORE_SEL = '.scoreboard-status, .scoreboard-scores, .c-scoreboard-score__period, .c-scoreboard-score, .c-scoreboard-score__heading';

      let scoreDiv = null;
      let score = null, set = null, jeu = null;
      for (let attempt = 0; attempt < 4; attempt++) {
        scoreDiv = document.querySelector(SCORE_SEL);
        if (!scoreDiv) {
          try {
            const iframe = document.querySelector('iframe');
            if (iframe && iframe.contentDocument) {
              scoreDiv = iframe.contentDocument.querySelector(SCORE_SEL);
            }
          } catch (e) {
            // silence
          }
        }
        score = readScore();
        set = readSet();
        jeu = readJeu();
        if (scoreDiv && score) break;
        await sleep(400);
      }

      const players = window._martingale.getPlayers();
      const isMatchPage = !!scoreDiv;
      // Page de fin de match : le scoreboard (score final) reste affiché, seul ce panneau
      // apparaît. Mêmes classes que le Selenium (conf/classes.py 'end_match_stats' :
      // mobile/old_site 'after-game-info__text', new_site 'game-over-panel-banner') + le
      // panneau "Événement terminé... nous recueillons ses statistiques" qui s'affiche
      // juste après la fin (avant le vrai after-game-info__text) -- sans cette classe, le
      // bot restait bloqué indéfiniment sur "ON ATTEND LE RESULTAT" alors que le marché
      // était déjà "Événement bloqué" côté 1xBet (constaté en live le 2026-11-15 sur un
      // pari 300).
      // 3e variante constatée le 2026-11-17 (spasov-yanaki-milev) : aucune des classes
      // ci-dessus, juste <h2 class="ui-section-nav__title">Événement terminé</h2> -- 1xBet
      // fait visiblement évoluer cette UI sans classe CSS stable d'une version à l'autre.
      // Repli sur le TEXTE du titre de la page plutôt qu'une classe de plus, pour ne pas
      // avoir à rechasser une 4e variante la prochaine fois.
      // 4e variante constatée le 2026-11-20 (william-rejchtman-vinciguerra) : la page
      // "Résumé du match" en layout DESKTOP (1xBet bascule dessus une fois le match
      // réellement terminé, même avec ?platform_type=mobile dans l'URL) -- le titre
      // "Événement terminé" y est affiché dans un bandeau d'en-tête différent, pas dans
      // .ui-section-nav__title (qui n'existe pas sur cette page). Au lieu de rechasser
      // encore une classe précise, on scanne maintenant TOUT élément de titre/en-tête
      // générique (h1/h2/h3 ou classe contenant "title"/"header") pour ce texte -- couvre
      // mobile et desktop sans dépendre d'une classe CSS spécifique à l'un ou l'autre.
      const titleTexts = qsa('h1, h2, h3, [class*="title" i], [class*="header" i]')
        .map(el => (el.textContent || '').trim().toLowerCase());
      const hasEndedTitle = titleTexts.some(t => t.includes('événement terminé') || t.includes('evenement termine'));
      const matchEnded = !!qs('.after-game-info__text, .game-over-panel-banner, .game-over-panel__progress')
        || hasEndedTitle;
      // Solde du compte -- attribut data-gtm vu sur la variante desktop
      // ("account-balance-value-desktop"), sélecteur "contains" pour couvrir aussi une
      // éventuelle variante "-mobile" sans avoir à la connaître précisément. Absent sur
      // la page de live mobile normale (seulement vu sur la page "Résumé du match"
      // desktop après fin de match, 2026-11-20) -- balance reste donc null la plupart
      // du temps, mis à jour quand l'occasion se présente plutôt que recherché activement.
      const balanceEl = qs('[data-gtm*="account-balance-value"]');
      const balance = balanceEl ? parseFloat((balanceEl.textContent || '').replace(',', '.')) : null;
      return { score, set_actuel: set, jeu_actuel: jeu, players, url: location.href, isMatchPage, matchEnded, balance };
    },

    getPlayers() {
      // Port de GetPlayersName.py : retire le suffixe entre parenthèses (seed/pays), ex. "Nom (3)".
      const clean = (s) => (s || '').split('(')[0].trim();
      const els = qsa(SEL.player_names);
      if (els.length >= 2) return { p1: clean(els[0].textContent), p2: clean(els[1].textContent) };
      return { p1: null, p2: null };
    },

    async placeBet({ market, mise, tab_index }) {
      // 1) Sélectionner le bon onglet marché si nécessaire
      if (tab_index != null) {
        const tabs = qsa(SEL.market_tabs);
        if (tabs[tab_index]) tabs[tab_index].click();
        await sleep(500);
      }

      // 2) Trouver le bon item de pari par intitulé de marché
      const betItems = qsa(SEL.market_bets);
      let targetItem = null;
      for (const item of betItems) {
        const title = qs(SEL.market_bet_title, item)?.textContent?.trim() || '';
        if (market && title.toLowerCase().includes(market.toLowerCase())) {
          targetItem = item;
          break;
        }
      }

      if (!targetItem && betItems.length > 0) {
        targetItem = betItems[0]; // fallback : premier pari disponible
      }

      if (!targetItem) return { success: false, error: 'market_not_found', market };

      const oddEl = qs(SEL.market_bet_odd, targetItem);
      const cote = oddEl ? parseFloat(oddEl.textContent.replace(',', '.')) : null;
      targetItem.click();
      await sleep(800);

      // 3) Remplir la mise dans le betslip
      const input = await waitFor(SEL.betslip_input, 4000);
      if (!input) return { success: false, error: 'betslip_input_not_found' };

      input.focus();
      input.select();
      // Vider puis taper la mise
      const nativeInputSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      nativeInputSetter.call(input, String(mise));
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
      await sleep(400);

      return { success: true, cote, market, mise };
    },

    // Port de PlacerMise (Functions/PlacerMise.py) : l'input de mise est cherché DANS le
    // wrapper cpn_amount (quick-coupon-bet-amount__steps), pas globalement sur la page.
    async setStake(mise) {
      // Repli waitForVisible (pas waitFor) : même classe de bug que validateBet
      // (incident 2026-11-02, 405 sur LiveBet/Secure/MakeBetWeb) -- ici constaté sur
      // LiveBet-update/Open/UpdateCoupon. SEL.betslip_input a deux variantes
      // ('.ui-number-input__field, .sb-bet-slip-loader__input input') qui peuvent
      // coexister dans le DOM (mode caché + mode actif) ; sans filtre de visibilité,
      // le mauvais input pouvait recevoir la mise et declencher un appel malforme.
      const wrapper = await waitFor('.quick-coupon-bet-amount__steps', 5000);
      const input = wrapper ? qs('.ui-number-input__field', wrapper) : await waitForVisible(SEL.betslip_input, 5000);
      if (!input) return { success: false, error: 'betslip_input_not_found' };

      input.focus();
      input.select();
      const nativeInputSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      nativeInputSetter.call(input, String(mise));
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
      await sleep(400);

      // Vérification (comme ValidationDuParis.py) : si la valeur n'a pas pris, retenter une fois.
      if (input.value !== String(mise)) {
        nativeInputSetter.call(input, String(mise));
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
        await sleep(400);
      }

      return { success: input.value === String(mise), mise };
    },

    async validateBet({ confirm = true, expected_mise = null } = {}) {
      if (!confirm) return { validated: false };
      const btn = await waitForVisible(SEL.betslip_confirm, 3000);
      if (!btn) return { validated: false, error: 'confirm_button_not_found' };

      // Revérifie la mise juste avant de cliquer -- port du même garde-fou que la
      // branche Selenium (ValidationDuParis.py : relit cpn_amount_input et compare à
      // config.mise avant de cliquer "Placer le pari", sinon retente PlacerMise). Le
      // chemin bridge faisait confiance à setStake() plus tôt dans le flux sans jamais
      // revérifier ici -- un champ resté sur une ancienne valeur (ex: setStake a écrit
      // dans le mauvais input à cause de l'ambiguïté quick-coupon/sb- déjà rencontrée
      // sur ce fichier) validait alors un pari avec un montant différent de celui
      // voulu (signalé le 2026-11-03). expected_mise optionnel : si absent, pas de
      // vérification (compat avec d'éventuels appels qui n'en fournissent pas).
      if (expected_mise !== null && expected_mise !== undefined) {
        const wrapper = await waitFor('.quick-coupon-bet-amount__steps', 1000);
        const stakeInput = wrapper ? qs('.ui-number-input__field', wrapper) : await waitForVisible(SEL.betslip_input, 1000);
        const actual = stakeInput ? stakeInput.value : null;
        if (actual !== String(expected_mise)) {
          return { validated: false, error: 'mise_mismatch', expected: expected_mise, actual };
        }
      }

      // Ensemble UNIFIÉ de tout ce qui peut signaler un résultat, toasts
      // (.ui-notification-alert--status-*, mobile_site) ET messages inline new_site
      // (.c-bet-place__message--win/lose, cf. SEL.betslip_result_win/lose) --
      // consolidé le 2026-11-08 : avant, seuls les toasts étaient attendus (waitFor)
      // dans le flux principal, et les messages new_site n'étaient regardés qu'en
      // tout dernier recours via un qs() instantané sans attente. Sur une page où le
      // signal passe uniquement par les messages new_site, ça faisait perdre 6s pour
      // rien avant de retomber sur une vérification instantanée elle-même sujette à
      // rater le message s'il arrivait une fraction de seconde trop tard (rapporté le
      // 2026-11-08 : "régulièrement... considère le pari validé alors que la fenêtre
      // n'est pas apparue" OU l'inverse).
      const successSel = '.ui-notification-alert--status-success, .c-bet-place__message--win';
      const errorSel = '.ui-notification-alert--status-error, .ui-notification-alert--status-question, .c-bet-place__message--lose';
      const anySel = `${successSel}, ${errorSel}`;

      // Nettoyage AVANT de cliquer : supprime (pas juste "clic fermer", qui suppose à
      // tort un bouton de fermeture ET une suppression immédiate du DOM) tout élément
      // déjà présent de CET ensemble unifié -- sans ça, un message new_site laissé par
      // un pari précédent (jamais couvert par l'ancien nettoyage, qui ne ciblait que les
      // toasts) peut faire déclarer CE pari validé par le fallback alors que rien n'a
      // été réellement soumis pour lui (même classe de faux positif que celui du
      // 2026-11-02, mais via le sélecteur new_site resté hors du nettoyage).
      for (const stale of qsa(anySel)) {
        const closeBtn = qs('.ui-notification-base__close', stale) || qs('.ui-notification-base__close');
        if (closeBtn) closeBtn.click();
        stale.remove();
      }
      // Attend que ça ait vraiment disparu du DOM avant de cliquer (l'animation de
      // fermeture peut prendre plus que les 200ms d'un sleep fixe).
      {
        const staleWaitStart = Date.now();
        while (qs(anySel) && Date.now() - staleWaitStart < 1000) await sleep(100);
      }

      btn.click();
      await sleep(1500);

      // Boucle de polling UNIQUE sur l'ensemble unifié (au lieu de deux waitFor
      // séquentiels qui ne couvraient que les toasts) -- budget total 6s après le
      // sleep(1500) initial, soit 7.5s après le clic, identique à avant mais sans le
      // temps perdu sur des sélecteurs qui ne peuvent jamais matcher sur ce site_type.
      const pollStart = Date.now();
      while (Date.now() - pollStart < 6000) {
        const notif = qs(anySel);
        if (notif) {
          const text = (notif.textContent || '').trim();
          const isError = notif.matches(errorSel);
          const closeBtn = qs('.ui-notification-base__close', notif) || qs('.ui-notification-base__close');
          if (closeBtn) closeBtn.click();
          notif.remove();
          if (!isError) {
            // Toast mobile_site : le texte doit contenir "effectué" pour être un
            // vrai succès (même garde-fou qu'avant la consolidation). Message
            // inline new_site (.c-bet-place__message--win) : accepté par sa seule
            // présence, comme l'ancien fallback le faisait déjà.
            const accepted = notif.matches('.c-bet-place__message--win') || /effectu/i.test(text);
            return { validated: true, accepted, message: text };
          }
          const alreadyPlaced = /déjà|peut être accepté/i.test(text);
          return { validated: true, accepted: alreadyPlaced, message: text };
        }
        await sleep(100);
      }

      return { validated: false, error: 'no_confirmation_found' };
    },

    async deleteBet() {
      const delBtns = qsa(SEL.betslip_delete);
      for (const btn of delBtns) { btn.click(); await sleep(200); }
      return { deleted: delBtns.length };
    },

    getResult() {
      const win = qs(SEL.betslip_result_win);
      const lose = qs(SEL.betslip_result_lose);
      if (win) return { result: 'WIN' };
      if (lose) return { result: 'LOSE' };
      return { result: null };
    },

    // ATTENTION (2026-08-26) : cliquer sur le bouton de recherche NAVIGUE vers une page
    // dédiée /search-events (ce n'est plus une modal en overlay) — cette navigation détruit
    // le contexte JS en cours d'exécution. On sépare donc en deux actions distinctes :
    // clickSearchButton() (retourne aussitôt après le clic) puis, une fois le content script
    // réinjecté sur la nouvelle page, searchOnResultsPage() (tape le texte, lit les résultats).
    async clickSearchButton() {
      // Markup change constate le 2026-10-16 (inspection live) : l'ancienne classe
      // .home-navigation__link--search n'existe plus, remplacee par
      // <a href="/fr/search-events?tab=live" aria-label="Recherche" ...>. On garde
      // l'ancien selecteur en repli au cas ou il reapparaisse sur une autre page/version.
      const searchBtn = await waitFor('a[aria-label="Recherche"], .home-navigation__link--search', 20000);
      if (!searchBtn) return { success: false, error: 'search_button_not_found' };
      searchBtn.click();
      return { success: true };
    },

    async searchOnResultsPage({ equipe1, equipe2 }) {
      const modalContent = await waitFor('.search-app__content', 15000);
      if (!modalContent) return { found: false, error: 'search_modal_not_found' };

      // Le switch "Tous / En direct / Avant-match" est sur "En direct" par defaut
      // (search-app-controls__switches) -- un match qui n'a pas encore commence
      // (pari pre-match depuis Telegram) n'apparaissait donc jamais dans les
      // resultats (constate le 2026-10-16). On bascule sur "Tous", AVANT et APRES
      // la saisie (le simple .click() sur le <label> seul ne suffisait pas --
      // constate par l'utilisateur, l'onglet restait sur "En direct" -- on clique
      // aussi le <input type=radio> sous-jacent avec les bons evenements).
      const clickTousFilter = () => {
        const switchLabels = qsa('.search-app-controls__switches .ui-switches-switch', modalContent);
        const tousLabel = switchLabels.find(l => (l.textContent || '').trim().toLowerCase() === 'tous');
        if (!tousLabel) return false;
        tousLabel.click();
        const radio = qs('input[type="radio"]', tousLabel);
        if (radio && !radio.checked) {
          const nativeCheckedSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'checked').set;
          nativeCheckedSetter.call(radio, true);
          radio.dispatchEvent(new Event('click', { bubbles: true }));
          radio.dispatchEvent(new Event('change', { bubbles: true }));
        }
        return true;
      };
      clickTousFilter();
      await sleep(400);

      const inputSelectors = [
        '.games-search-modal__input', 'input.ui-field__input', 'input.ui-search-default',
        'input.search-app-head__search', 'input.ui-field__input.search-app-head__search',
      ];
      let input = null;
      for (const sel of inputSelectors) {
        input = qs(sel, modalContent);
        if (input) break;
      }
      if (!input) return { found: false, error: 'search_input_not_found' };

      const term = `${equipe1} - ${equipe2}`;
      const nativeInputSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      nativeInputSetter.call(input, term);
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));

      await sleep(300);
      clickTousFilter();

      const cardsFound = await waitFor('.ui-game-card__content', 15000);
      if (!cardsFound) return { found: false, error: 'no_search_results' };
      await sleep(1500);
      clickTousFilter();

      const norm = (s) => (s || '').toLowerCase().trim();
      const loose = (a, b) => norm(a).includes(norm(b)) || norm(b).includes(norm(a));

      // Extrait {team1, team2, url} d'une carte, ou null si illisible.
      // Markup change constate le 2026-10-16 (inspection live) :
      // .ui-game-card-scoreboard-teams-name__caption n'existe plus. Priorite aux
      // data-test (plus stables, pensés pour les tests E2E), repli sur la classe
      // actuelle .ui-game-card-scoreboard__name, puis l'ancienne methode au cas ou.
      const extractCandidate = (m) => {
        let team1 = null, team2 = null;
        const t1El = qs('[data-test="betting-ui-game-card-scoreboard-first-team-name"]', m);
        const t2El = qs('[data-test="betting-ui-game-card-scoreboard-second-team-name"]', m);
        if (t1El && t2El) {
          team1 = t1El.textContent.trim();
          team2 = t2El.textContent.trim();
        } else {
          const teamNames = qsa('.ui-game-card-scoreboard__name, .ui-game-card-scoreboard-teams-name__caption', m);
          if (teamNames.length >= 2) {
            team1 = teamNames[0].textContent.trim();
            team2 = teamNames[1].textContent.trim();
          } else {
            const scoreboard = qs('.ui-game-card-scoreboard', m);
            const teamsText = scoreboard ? scoreboard.textContent : '';
            if (teamsText.includes(' - ')) {
              [team1, team2] = teamsText.split(' - ').map(s => s.trim());
            }
          }
        }
        const a = m.querySelector('a');
        const link = a ? a.href : null;
        if (!team1 || !team2 || !link) return null;
        return { team1, team2, url: link };
      };

      // Verifie les cartes deja rendues ; retourne le match si trouve.
      const checkCurrentCards = () => {
        for (const m of qsa('.search-game-card', modalContent)) {
          const c = extractCandidate(m);
          if (c && loose(c.team1, equipe1) && loose(c.team2, equipe2)) return c;
        }
        return null;
      };

      // Liste a chargement au scroll (constate le 2026-10-16 : le bon match
      // apparaissait tout en bas, jamais rendu sans scroller) -- scrolle le
      // conteneur de resultats en verifiant APRES CHAQUE etape si le match est
      // deja la (retour immediat des que trouve, pas d'attente de fin de liste
      // -- sinon flaky : un plateau de chargement temporaire pouvait faire
      // sortir de la boucle avant que le vrai match ait eu le temps d'apparaitre,
      // constate le 2026-10-16 en conditions reelles malgre un dry-run concluant).
      // PAS de scroll sur window/document ici : ca faisait revenir le filtre
      // sur "En direct" (effet de bord cote page hors du modal).
      let found = checkCurrentCards();
      if (found) return { found: true, url: found.url, team1: found.team1, team2: found.team2 };

      const scrollContainer = qs('.search-app-body', modalContent) || qs('.search-games-list', modalContent) || modalContent;
      let previousCount = 0;
      for (let i = 0; i < 25; i++) {
        const count = qsa('.search-game-card', modalContent).length;
        if (count === previousCount && i > 0) break;
        previousCount = count;
        scrollContainer.scrollTop = scrollContainer.scrollHeight;
        scrollContainer.dispatchEvent(new Event('scroll', { bubbles: true }));
        await sleep(450);
        clickTousFilter();

        found = checkCurrentCards();
        if (found) return { found: true, url: found.url, team1: found.team1, team2: found.team2 };
      }

      const candidates = qsa('.search-game-card', modalContent)
        .map(extractCandidate)
        .filter(Boolean);

      return { found: false, candidates };
    },

    // Port de GetBetOld (Functions/GetBetOld.py, branche non-allScriptType/mobile_site) :
    // cherche le bouton de marché par .ui-market__name, clique, vérifie l'ajout au coupon rapide
    // (.quick-coupon-events-card) et retire+réessaie si le mauvais pari a été ajouté.
    // Validé en conditions réelles le 2026-08-25 (paris simples).
    //
    // Récupération auto (retour utilisateur 2026-08-25) : il arrive que 1xBet n'affiche plus
    // aucun marché (bug côté site) — le correctif connu est de changer d'onglet de catégorie
    // puis de revenir sur "Temps réglementaire" pour forcer le rechargement. Fait une fois si
    // aucun bouton de marché n'est trouvé du tout avant d'abandonner.
    async selectMarketByText(selection, _retried = false) {
      // Ouvrir les groupes de marchés fermés — Selenium peut cliquer un élément du DOM
      // même replié dans certains cas ; on le rend explicitement visible pour un clic JS fiable.
      for (let round = 0; round < 3; round++) {
        const headers = qsa('.game-markets-group-header');
        let clicked = 0;
        for (const h of headers) {
          if (!h.className.includes('is-opened')) { h.click(); clicked++; await sleep(150); }
        }
        if (clicked === 0) break;
        await sleep(400);
      }

      const norm = (s) => (s || '').toLowerCase().trim();
      const betButtons = qsa('.game-markets-group__market');

      if (betButtons.length === 0 && !_retried) {
        const recovered = await window._martingale._reloadMarketsViaCategoryToggle();
        if (recovered) return window._martingale.selectMarketByText(selection, true);
      }

      const candidates = [];
      let foundLocked = false;
      for (const btn of betButtons) {
        const nameEl = qs('.ui-market__name', btn);
        const name = nameEl ? nameEl.textContent.trim() : '';
        if (!name) continue;
        const isLocked = btn.className.includes('locked') || btn.disabled;
        if (!norm(name).includes(norm(selection))) {
          if (!isLocked) candidates.push(name);
          continue;
        }
        // Le marché ciblé existe mais est temporairement verrouillé (cote suspendue) —
        // différent d'un marché absent : ne doit pas compter comme "jamais affiché"
        // côté Python (cf. FisrtGameBet.py, retrait définitif du scriptType).
        if (isLocked) { foundLocked = true; continue; }

        btn.click();
        await sleep(800);

        const card = await waitFor('.quick-coupon-events-card', 3000);
        const cardText = card ? card.textContent.toLowerCase() : '';
        if (!cardText.includes(norm(selection))) {
          const removeBtn = card && qs('.quick-coupon-events-card__remove', card);
          if (removeBtn) { removeBtn.click(); await sleep(300); }
          candidates.push(name);
          continue;
        }

        const oddEl = qs('.ui-market__value', btn);
        const cote = oddEl ? parseFloat(oddEl.textContent.replace(',', '.')) : null;
        return { success: true, cote };
      }

      if (foundLocked) {
        return { success: false, error: 'market_locked', candidates };
      }

      if (candidates.length === 0 && !_retried) {
        const recovered = await window._martingale._reloadMarketsViaCategoryToggle();
        if (recovered) return window._martingale.selectMarketByText(selection, true);
      }

      return { success: false, error: 'selection_not_found', candidates };
    },

    // Clique un autre onglet de catégorie puis revient sur "Temps réglementaire" pour
    // forcer 1xBet à recharger la liste des marchés (correctif observé manuellement).
    async _reloadMarketsViaCategoryToggle() {
      const listWrapper = await waitFor('.ui-sub-game-tabs__list', 3000);
      if (!listWrapper) return false;
      const options = qsa('.ui-sub-game-tabs__item', listWrapper);
      const current = options.find(o => o.className.includes('is-selected'));
      const other = options.find(o => o !== current);
      const target = options.find(o => /temps r.glementaire/i.test(o.textContent));
      if (!other || !target) return false;

      other.click();
      await sleep(600);
      target.click();
      await sleep(800);
      return true;
    },

    // Alias conservé pour compat (PlacerPari/OneXBetBridge) : ignore categorie/type_de_pari,
    // ce flux (paris tipster) ne passe pas par le dropdown AfficherParisMobile.
    async selectMarket({ categorie, type_de_pari, selection }) {
      return window._martingale.selectMarketByText(selection);
    },

    // Port de la lecture "balle" de GetBetOld.py (branche allScriptType, mobile_site) :
    // scoreboard_player_score → ball_container → score_ball. Retourne un booléen équivalent
    // à `len(first_player) > 0` côté Selenium — la décision (win_type, sType) reste en Python.
    readBallIndicator() {
      const players = qsa('.scoreboard-periods-column__body');
      if (!players.length) return { success: false, error: 'scoreboard_player_score_not_found' };
      const container = qs('.scoreboard-periods-column__td--has-inning', players[0]);
      if (!container) return { success: false, error: 'ball_container_not_found' };
      const balls = qsa('.scoreboard-periods__inning', container);
      return { success: true, hasBall: balls.length > 0 };
    },

    // DEBUG uniquement — liste les options de la barre de catégories déjà visible
    // (ui-sub-game-tabs__list), sans cliquer aucune.
    async debugListCategoryOptions() {
      const listWrapper = await waitFor('.ui-sub-game-tabs__list', 5000);
      const options = listWrapper ? qsa('.ui-sub-game-tabs__item', listWrapper).map(o => o.textContent.trim()) : [];
      return { success: true, options };
    },

    // Port de RetourTpsRegMobile (Functions/retour_section_tps_reglementaire.py) : clique
    // l'option déjà visible dans la barre de catégories (ui-sub-game-tabs__list) — sur
    // mobile_site cette liste est affichée directement, ce n'est pas un dropdown à ouvrir.
    async clickCategoryOption(text) {
      const urlBefore = location.href;
      const listWrapper = await waitFor('.ui-sub-game-tabs__list', 5000);
      if (!listWrapper) return { success: false, error: 'category_list_not_found' };
      const norm = (s) => (s || '').toLowerCase().trim();
      const options = qsa('.ui-sub-game-tabs__item', listWrapper);
      for (const opt of options) {
        if (norm(opt.textContent) === norm(text)) {
          opt.click();
          await sleep(400);
          if (matchSlug(location.href) !== matchSlug(urlBefore)) return { success: false, error: 'unexpected_navigation' };
          return { success: true };
        }
      }
      return { success: false, error: 'category_option_not_found' };
    },

    // Port de AfficherParisMobile (Functions/AfficherParis.py, branche allScriptType) :
    // clique la catégorie déjà visible dans la barre ui-sub-game-tabs__list, puis filtre par
    // `key` via la recherche de marché (game-search*). categorie_text et key sont déjà
    // calculés par le code Python (theset/args/key) — ici on ne fait QUE le geste DOM.
    //
    // Garde de sécurité (incident du 2026-08-25 : un clic ambigu a navigué vers un autre match) :
    // on vérifie l'URL avant/après chaque clic et on annule si elle change de façon inattendue.
    // Port fidèle d'AfficherParisMobile (Selenium) : la sélection de catégorie dans le
    // dropdown ne se fait qu'UNE fois (select_option.click()), puis la recherche de texte
    // (key) est retentée en boucle par l'appelant sans rouvrir/re-cliquer le dropdown à
    // chaque tentative — cf. selectCategoryOption + searchMarketKey ci-dessous.
    async selectCategoryOption(categorie_text) {
      const urlBefore = location.href;

      const listWrapper = await waitFor('.ui-sub-game-tabs__list', 5000);
      if (!listWrapper) return { success: false, error: 'category_list_not_found' };

      const norm = (s) => (s || '').toLowerCase().trim();
      const options = qsa('.ui-sub-game-tabs__item', listWrapper);
      let matched = null;
      for (const opt of options) {
        if (norm(opt.textContent) === norm(categorie_text)) { matched = opt; break; }
      }
      if (!matched) return { success: false, error: 'category_option_not_found', categorie_text };

      matched.click();
      await sleep(500);
      if (matchSlug(location.href) !== matchSlug(urlBefore)) return { success: false, error: 'unexpected_navigation', step: 'category_option' };

      return { success: true };
    },

    async searchMarketKey(key, categorie_text = null, _retried = false) {
      const urlBefore = location.href;
      const toolbar = qs('.game-search');
      const searchInput = toolbar ? qs('input.game-search__input', toolbar) : qs('input.game-search__input');
      if (!searchInput) return { success: false, error: 'search_input_not_found' };

      const nativeInputSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      nativeInputSetter.call(searchInput, '');
      searchInput.dispatchEvent(new Event('input', { bubbles: true }));
      nativeInputSetter.call(searchInput, key);
      searchInput.dispatchEvent(new Event('input', { bubbles: true }));
      searchInput.dispatchEvent(new Event('change', { bubbles: true }));
      await sleep(600);
      if (matchSlug(location.href) !== matchSlug(urlBefore)) return { success: false, error: 'unexpected_navigation', step: 'search_input' };

      const container = await waitFor('.game-markets-content', 2000);
      // Bug connu du site : la liste des marchés reste parfois vide après une recherche,
      // même quand le conteneur existe. Correctif observé manuellement : basculer sur un
      // autre onglet de catégorie puis revenir sur "Temps réglementaire" force le rechargement
      // — mais ça change d'onglet, donc si on cherchait dans une catégorie précise
      // (categorie_text), il faut la re-sélectionner avant de rechercher à nouveau.
      const hasMarkets = container && qsa('.game-markets-group__market', container).length > 0;
      if (!hasMarkets && !_retried) {
        const recovered = await window._martingale._reloadMarketsViaCategoryToggle();
        if (recovered) {
          if (categorie_text) {
            const catResult = await window._martingale.selectCategoryOption(categorie_text);
            if (!catResult.success) return catResult;
          }
          return window._martingale.searchMarketKey(key, categorie_text, true);
        }
      }
      if (!container) return { success: false, error: 'bet_list_container_not_found', key };
      if (!hasMarkets) return { success: false, error: 'empty_market_list', key };

      return { success: true };
    },

    // Alias conservé (compat) : fait les deux étapes d'un coup, pour du code appelant qui
    // n'a pas besoin du fallback sur plusieurs clés.
    async openCategoryAndSearch({ categorie_text, key }) {
      const catResult = await window._martingale.selectCategoryOption(categorie_text);
      if (!catResult.success) return catResult;
      return window._martingale.searchMarketKey(key, categorie_text);
    },

    async selectCombinedMarkets(legs) {
      const constructorBtn = await waitFor('.ico--constructor-bet', 20000);
      if (!constructorBtn) return { success: false, error: 'constructor_bet_not_found' };
      constructorBtn.click();
      await sleep(1500);

      const results = [];
      for (const leg of legs) {
        const r = await window._martingale.selectMarket(leg);
        results.push(r);
        if (!r.success) return { success: false, error: 'leg_failed', leg, results };
        await sleep(1000);
      }

      const redirectBtn = await waitFor('.quick-coupon-header__redirect', 20000);
      if (!redirectBtn) return { success: false, error: 'combo_redirect_not_found', results };
      redirectBtn.click();
      await sleep(1000);

      return { success: true, results };
    },

    // Port de PlacerCode (Functions/PlacerCode.py) — classes tirées de conf/classes.py
    // (coupon_loader_toggle='coupon-loader-toggle', coupon_loader_input='coupon-loader__input').
    async loadCouponCode(code) {
      const toggle = await waitFor('.coupon-loader-toggle', 10000);
      if (!toggle) return { success: false, error: 'coupon_toggle_not_found' };
      const inputBefore = qs('.coupon-loader__input input, input.coupon-loader__input');
      if (!inputBefore || !inputBefore.offsetParent) {
        toggle.click();
        await sleep(600);
      }

      const input = await waitFor('.coupon-loader__input input, input.coupon-loader__input', 8000);
      if (!input) return { success: false, error: 'coupon_input_not_found' };

      const nativeInputSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      nativeInputSetter.call(input, String(code));
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
      await sleep(500);

      const boxes = qsa('.coupon-loader__box');
      let chargerBtn = null;
      for (const box of boxes) {
        for (const btn of qsa('button', box)) {
          if (btn.textContent.trim().toLowerCase().includes('charger')) { chargerBtn = btn; break; }
        }
        if (chargerBtn) break;
      }
      if (!chargerBtn) return { success: false, error: 'charger_button_not_found' };

      chargerBtn.removeAttribute('disabled');
      chargerBtn.classList.remove('ui-button--is-disabled');
      chargerBtn.click();
      await sleep(1500);

      return { success: true };
    },

    // Port de classementeDeMatch (Functions/ScriptRechercheDeMatch.py, page desktop
    // "line"/à venir, site_type='new_site') — étape 1 : liste des ligues visibles sur la
    // page d'accueil des paris à venir. Classes desktop (conf/classes.py) :
    // dashboard_champ='dashboard-champ', dashboard_champ_name='dashboard-champ-name__label--is-link'.
    async scanLeagueList() {
      console.log('[scanLeagueList] début');
      // La page charge les ligues en plusieurs vagues asynchrones, avec des paliers
      // trompeurs (ex: se stabilise à 4 pendant ~1s avant de sauter à 16) — 2 lectures
      // consécutives identiques ne suffisent pas à garantir que le chargement est
      // terminé. On exige 3 lectures consécutives identiques ET un temps d'observation
      // minimum avant d'accepter le compte comme définitif.
      let champEls = [];
      let stableCount = 0;
      let previousCount = -1;
      const minAttemptsBeforeAccept = 5; // ~2.5s à 500ms/tentative
      for (let i = 0; i < 30; i++) {
        champEls = qsa('.dashboard-champ');
        console.log(`[scanLeagueList] tentative ${i}: ${champEls.length} .dashboard-champ`);
        if (champEls.length && champEls.length === previousCount) {
          stableCount++;
        } else {
          stableCount = 1;
        }
        previousCount = champEls.length;
        if (stableCount >= 3 && i >= minAttemptsBeforeAccept) break;
        await sleep(500);
      }

      const leagues = [];
      for (const champ of champEls) {
        const nameEl = qs('.dashboard-champ-name__label--is-link', champ);
        if (!nameEl) continue;
        const name = nameEl.textContent.trim();
        const href = nameEl.href || nameEl.getAttribute('href');
        if (name && href) leagues.push({ name, href });
      }
      console.log('[scanLeagueList] fin, leagues:', leagues.length);
      return { success: true, leagues };
    },

    // Port de newclassementeDeMatch (classement "complet", Selenium) : au lieu des seules
    // ligues mises en avant sur /line/tennis, parcourt le menu latéral complet des
    // compétitions. Mêmes classes et mêmes exclusions que le code Selenium d'origine
    // (Functions/ScriptRechercheDeMatch.py::newclassementeDeMatch) : un groupe sans
    // sous-compétitions est pris tel quel, sinon on le déplie, on lit ses sous-items,
    // puis on le referme.
    async scanFullLeagueMenu() {
      console.log('[scanFullLeagueMenu] début');
      if (!await waitFor('.sports-menu-app-sport', 15000)) {
        return { success: false, error: 'menu_not_found', leagues: [] };
      }
      const country = qs('.sports-menu-group-by-country');
      if (!country) return { success: false, error: 'country_group_not_found', leagues: [] };

      const GROUP_EXCLUDED = ['double', 'spéciaux', 'special', 'mixte', 'gagnant', 'winner', 'utr'];
      const LINK_EXCLUDED = ['double', 'spéciaux', 'mixte', 'gagnant', 'winner', 'utr'];
      const SUB_ITEM = 'sports-menu-app-champ-with-sub-champs-group__item';
      const leagues = [];
      const seen = new Set();
      const add = (name, href) => {
        if (!href || seen.has(href)) return;
        seen.add(href);
        leagues.push({ name, href });
      };

      // Liste à chargement au scroll (même symptôme que searchMatchInModal, cf.
      // commentaire plus haut dans ce fichier : seuls les groupes déjà rendus dans
      // le DOM sont vus par qsa, le reste n'apparaît qu'en scrollant -- sans ça,
      // le scan complet ne remontait que ~28 compétitions au lieu de la totalité
      // réellement offerte par 1xBet (constaté le 2026-11-16). On scrolle le
      // conteneur pays jusqu'à ce que le nombre de groupes rendus se stabilise.
      let previousGroupCount = 0;
      for (let i = 0; i < 25; i++) {
        const count = qsa('.sports-menu-group-by-champ', country).length;
        if (count === previousGroupCount && i > 0) break;
        previousGroupCount = count;
        country.scrollTop = country.scrollHeight;
        country.dispatchEvent(new Event('scroll', { bubbles: true }));
        await sleep(450);
      }

      for (const group of qsa('.sports-menu-group-by-champ', country)) {
        const text = (group.innerText || '').toLowerCase();
        if (GROUP_EXCLUDED.some(w => text.includes(w))) continue;
        const linkContent = qs('.ui-nav-link__content', group);
        if (!linkContent) continue;
        const href = linkContent.href || linkContent.getAttribute('href') || '';
        const title = linkContent.getAttribute('title') || '';
        if (!group.classList.contains(SUB_ITEM) && href) {
          add(title, href);
          continue;
        }

        linkContent.click();
        // Selenium lisait les sous-items juste après le clic : on attend leur apparition.
        for (let i = 0; i < 20 && !qsa('.' + SUB_ITEM).length; i++) await sleep(150);
        for (const sub of qsa('.' + SUB_ITEM)) {
          const subLink = qs('.ui-nav-link__content', sub);
          if (!subLink) continue;
          const name = (subLink.getAttribute('title') || subLink.innerText || subLink.getAttribute('aria-label') || '')
            .trim().replace(/\./g, '');
          const subHref = subLink.href || subLink.getAttribute('href') || '';
          if (LINK_EXCLUDED.some(w => subHref.toLowerCase().includes(w))) continue;
          add(name, subHref);
        }
        linkContent.click();
        // 2s dans le Selenium d'origine ; réduit pour que le parcours de tout le menu
        // reste sous le timeout côté Python (300s).
        await sleep(700);
      }
      console.log('[scanFullLeagueMenu] fin, leagues:', leagues.length);
      return { success: true, leagues };
    },

    // Étape 2 : matchs d'une page de ligue (desktop). Classes desktop (conf/classes.py) :
    // dashboard_champ_body_games='dashboard-champ-body__games', dashboard_game_block_row=
    // 'dashboard-game-block', team_wrap='dashboard-game-block__teams', team_name=
    // 'dashboard-game-team-info', match_link='dashboard-game-block__link', events_time=
    // 'dashboard-game-block__info' (contenant lui-même .dashboard-game-info__date/__time).
    async scanLeagueMatches() {
      const gamesContainer = await waitFor('.dashboard-champ-body__games', 8000);
      if (!gamesContainer) return { success: true, matches: [] };
      // Les lignes de match (équipes + lien) apparaissent avant que la date/heure ne soit
      // hydratée (chargement secondaire) — on attend qu'au moins une date soit non-vide
      // avant de scanner, sinon toutes les lignes ressortent avec date/time vides.
      for (let i = 0; i < 16; i++) {
        const firstDate = qs('.dashboard-game-info__date');
        if (firstDate && firstDate.textContent.trim()) break;
        await sleep(300);
      }

      const rows = qsa('.dashboard-game-block');
      const matches = [];
      for (const row of rows) {
        try {
          const teamWrap = qs('.dashboard-game-block__teams', row);
          const playerEls = teamWrap ? qsa('.dashboard-game-team-info', teamWrap) : [];
          const players = playerEls.map(p => p.textContent.split('(')[0].trim()).filter(Boolean);
          if (players.length < 2) continue;

          const linkEl = qs('.dashboard-game-block__link', row);
          const href = linkEl ? (linkEl.href || linkEl.getAttribute('href')) : null;
          if (!href) continue;

          const infoEl = qs('.dashboard-game-block__info', row);
          const dateEl = infoEl ? qs('.dashboard-game-info__date', infoEl) : null;
          const timeEl = infoEl ? qs('.dashboard-game-info__time', infoEl) : null;
          const dateText = dateEl ? dateEl.textContent.trim() : '';
          const timeText = timeEl ? timeEl.textContent.trim() : '';

          matches.push({ players, href, date: dateText, time: timeText });
        } catch (e) {
          continue;
        }
      }
      return { success: true, matches };
    },

    async getMatchList() {
      // Attendre que les blocs de ligue apparaissent (site lent après navigation fraîche,
      // beaucoup de données à charger — jusqu'à 25s observés en conditions réelles).
      const firstChamp = await waitFor('.dashboard-champ, .dashboard-champ-content', 25000);
      if (!firstChamp) return null;
      // Petit délai pour laisser les scores se charger
      await sleep(1200);

      // Retourne [{leagueName, matches:[{p1,p2,score,url,hasBall}]}]
      const champEls = qsa('.dashboard-champ, .dashboard-champ-content');
      if (!champEls.length) return null;

      const leagues = [];
      for (const champ of champEls) {
        const nameEl = champ.querySelector('.dashboard-champ-name__label--is-link, .c-events__liga');
        const leagueName = nameEl ? nameEl.textContent.trim().toLowerCase() : '';
        const matchEls = champ.querySelectorAll('.dashboard-game-block, .c-events-scoreboard__item');
        const matches = [];
        for (const matchEl of matchEls) {
          // Noms des joueurs : scopés à .dashboard-game-team-info__name (le conteneur
          // .dashboard-game-block__teams mélange noms ET score dans son textContent brut).
          const teamsWrap = matchEl.querySelector('.dashboard-game-block__teams, .ui-team-scores__teams, .c-events__teams');
          const nameEls = teamsWrap ? qsa('.dashboard-game-team-info__name', teamsWrap) : [];
          const clean = (s) => (s || '').split('(')[0].trim();
          let p1 = nameEls[0] ? clean(nameEls[0].textContent) : null;
          let p2 = nameEls[1] ? clean(nameEls[1].textContent) : null;
          if (!p1 && teamsWrap) {
            // Fallback ancien layout (mobile/old_site) : noms séparés par retour à la ligne
            const teams = teamsWrap.textContent.trim().split('\n').map(t => t.trim()).filter(Boolean);
            p1 = teams[0] || null;
            p2 = teams[1] || null;
          }

          // Score du jeu en cours : élément .ui-game-scores__item--sub, texte "(X) (Y)".
          let score = null;
          const subEl = matchEl.querySelector('.ui-game-scores__item--sub');
          if (subEl) {
            const nums = (subEl.textContent.match(/\(([^)]*)\)/g) || []).map(s => s.replace(/[()]/g, '').trim());
            if (nums.length >= 2) score = `${nums[0]}:${nums[1]}`;
          }

          // Score brut complet (jeux + points), même conteneur et même format que
          // l'ancien Selenium (bet_item.find_elements(By.CLASS_NAME, 'ui-game-scores').text,
          // comparé tel quel à config.score_to_start, ex: "00(0)00(0)") — indispensable
          // pour vérifier que le match est bien au tout début d'un set (jeux 0-0), pas
          // seulement que le point en cours est dans les tout premiers.
          let rawScore = null;
          const gameScoresEl = matchEl.querySelector('.ui-game-scores') || (subEl ? subEl.closest('[class*="game-scores"]') : null);
          if (gameScoresEl) {
            rawScore = gameScoresEl.textContent.replace(/\s+/g, '');
          }
          const linkEl = matchEl.querySelector('.dashboard-game-block__link, .c-events__name');
          const url = linkEl ? linkEl.href : null;
          // Scopé à gameScoresEl (équivalent du div_bet_score du Selenium d'origine,
          // cf. GetMatchScore.main / config.classes['score_ball_search']) et non à tout
          // matchEl : une recherche sur toute la ligne remontait parfois un indicateur
          // "inning" appartenant à une autre partie du bloc, faisant croire à une balle
          // au service alors qu'aucune n'était visible pour ce score.
          const hasBall = gameScoresEl
            ? qsa('.ui-game-scores__item--inning', gameScoresEl).length > 0
            : false;
          if (url) matches.push({ p1, p2, score, rawScore, url, hasBall });
        }
        leagues.push({ leagueName, matches });
      }
      return leagues;
    },
  };

  // ─── MutationObserver score — push automatique ───────────────────────────

  let lastScore = null;
  let lastJeu = null;

  function pushScoreIfChanged() {
    const score = readScore();
    if (!score) return;
    if (score !== lastScore) {
      lastScore = score;
      chrome.runtime.sendMessage({ action: 'score_update', score, url: location.href });
    }
    const jeu = readJeu();
    if (jeu && JSON.stringify(jeu) !== JSON.stringify(lastJeu)) {
      lastJeu = jeu;
      chrome.runtime.sendMessage({ action: 'game_update', jeu, set_actuel: readSet(), url: location.href });
    }
  }

  const observer = new MutationObserver(pushScoreIfChanged);
  observer.observe(document.body, { childList: true, subtree: true, characterData: true });

  // Lecture initiale
  setTimeout(pushScoreIfChanged, 1000);

  // Injecter aussi dans l'iframe si elle existe (retry toutes les 500ms pendant 5s)
  function injectIntoIframe() {
    try {
      const iframe = document.querySelector('iframe');
      if (iframe && iframe.contentWindow) {
        iframe.contentWindow._martingale = window._martingale;
        console.log('[1xBet] API injectée dans iframe ✓');
        return true;
      }
    } catch (e) {
      // silence on cross-origin errors
    }
    return false;
  }

  let attempts = 0;
  const iframeInterval = setInterval(() => {
    if (injectIntoIframe() || ++attempts > 10) {
      clearInterval(iframeInterval);
    }
  }, 500);

  console.log('[1xBet] window._martingale créé ✓');
  } catch (e) {
    console.error('[1xBet] ERREUR:', e);
  }
})();
