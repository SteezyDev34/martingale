// Content script Stake.bet — porte en JS pur (DOM direct, plus de Selenium) la
// logique de Functions/Bookmakers/StakeScraper.py. Les décisions "intelligentes"
// (résolution IA du bon match/bouton, labels via BetLabelsDB) restent côté Python ;
// ce script ne fait que des opérations DOM "bêtes" : chercher, cliquer, lire, taper.

(function () {
  try {
    if (window._martingale && window._martingale.__site === 'stake') return;

    // Chrome ralentit les setTimeout enchaînés d'un onglet en arrière-plan (jusqu'à un
    // réveil par MINUTE) -- or l'onglet du bot y est presque toujours : une recherche
    // sans résultat dépassait 90s (constaté le 2026-12-23). Le service worker n'est pas
    // ralenti : on lui demande aussi d'attendre, le premier des deux qui répond gagne.
    function sleep(ms) {
      return new Promise((resolve) => {
        setTimeout(resolve, ms);
        try {
          chrome.runtime.sendMessage({ action: 'sleep', ms }, (rep) => {
            if (!chrome.runtime.lastError && rep && rep.slept) resolve();
          });
        } catch (e) { /* extension rechargée : le setTimeout local suffit */ }
      });
    }

    // Attend la disparition du splash-screen Stake (GIF animé du logo, affiché à
    // chaque chargement/navigation tant que l'app n'est pas prête) -- trouvé le
    // 2026-11-10 suite à un retour utilisateur direct ("le loader du site est
    // encore en cours" pendant un échec) : <img class="loader ..." alt="loading"
    // src=".../stake-preloader-....gif"> dans le HTML initial, absent une fois
    // l'app chargée (vérifié : 0 occurrence après chargement complet). Signal
    // DOM fiable, contrairement à la classe "loading" du widget de stats
    // Sportradar qui reste collée indéfiniment (cf. _findPlayerStatContainer) --
    // à utiliser en priorité sur un simple délai fixe avant toute recherche.
    // maxMs généreux (ce n'est qu'un plafond de sécurité, on sort dès que le
    // splash disparaît) plutôt qu'un vrai délai d'attente.
    async function _waitForPreloaderGone(maxMs = 20000) {
      const deadline = Date.now() + maxMs;
      while (Date.now() < deadline) {
        if (!document.querySelector('img[alt="loading"]')) return true;
        await sleep(200);
      }
      console.warn('[_waitForPreloaderGone] splash encore présent après', maxMs, 'ms -- on continue quand même');
      return false;
    }

    // Clique un filtre de catégorie de marché par son libellé EXACT (ex: "Buts",
    // "Joueurs") -- sur l'onglet "Pari Multiple sur un Même Match" (SGM), des
    // sections entières de marchés (total par équipe, props joueur) ne sont
    // PAS montées dans le DOM tant que le bon filtre n'est pas sélectionné
    // (contrairement à la page marché standard où tout est déjà présent) --
    // constaté le 2026-11-12 sur bet #995 : "France total" et "Tirs cadrés du
    // joueur" invisibles en vue par défaut ("Tout"), apparus seulement après
    // avoir cliqué "Buts"/"Joueurs". No-op silencieux si le libellé n'existe
    // pas sur cette page (sport sans cette catégorie, ou page non-SGM) --
    // sans danger à appeler "au cas où" peu importe le sport/marché visé.
    //
    // Les éléments du menu latéral / de la barre du haut (data-testid "neo-*")
    // et les liens sont exclus : depuis la refonte Stake de décembre 2026, le
    // 1er "Tout" de la page est le lien du menu vers /sports/all -- le clic
    // quittait la page du match avant la lecture de la cote (constaté le
    // 2026-12-23, paris 1164 à 1167).
    function _findChip(label) {
      return Array.from(document.querySelectorAll('*')).find((e) => e.children.length === 0
        && (e.textContent || '').trim() === label
        && !e.closest('a[href], [data-testid^="neo-"]'));
    }

    async function _clickCategoryChip(label) {
      // Repasse d'abord par "Tout" -- le filtre choisi par un appel PRÉCÉDENT
      // (ex: "Buts" pour une jambe précédente du même SGM) reste actif tant
      // qu'on ne le change pas explicitement, et peut MASQUER des marchés
      // d'une autre catégorie (ex: "Double chance" invisible sous le filtre
      // "Buts") -- régression constatée le 2026-11-12 : la jambe X2 a échoué
      // après que la jambe "France total" ait laissé le filtre sur "Buts".
      // Repartir de "Tout" avant chaque nouveau filtre garantit un état
      // connu, indépendant de ce qu'une jambe précédente a cliqué.
      if (label !== 'Tout') {
        const reset = document.querySelector('[data-testid="tab-all"]') || _findChip('Tout');
        if (reset) {
          dispatchClick(reset.closest('button, [role="tab"], [role="button"]') || reset);
          await sleep(400);
        }
      }
      const el = (label === 'Tout' && document.querySelector('[data-testid="tab-all"]')) || _findChip(label);
      if (!el) return false;
      const clickable = el.closest('button, [role="tab"], [role="button"]') || el;
      dispatchClick(clickable);
      await sleep(600);
      return true;
    }

    function firstVisible(selectors) {
      for (const sel of selectors) {
        const els = Array.from(document.querySelectorAll(sel));
        for (const el of els) {
          if (el.offsetParent !== null) return el;
        }
      }
      return null;
    }

    function dispatchClick(el) {
      el.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    }

    // ─── État / session ──────────────────────────────────────────────────────

    const SEL_SESSION = [
      "[class*='userBalance']", "[class*='user-balance']",
      "[data-test='balance']", "[class*='HeaderUser']",
      "[class*='walletBalance']", "[class*='wallet-balance']",
      "button[class*='wallet']",
    ];

    function getState() {
      let loggedIn = false;
      for (const sel of SEL_SESSION) {
        const els = Array.from(document.querySelectorAll(sel));
        if (els.some((el) => (el.textContent || '').trim())) { loggedIn = true; break; }
      }
      if (!loggedIn) {
        const btns = Array.from(document.querySelectorAll('button'));
        loggedIn = !btns.some((b) => (b.textContent || '').toLowerCase().includes('connecter'));
      }
      return { loggedIn, url: location.href };
    }

    // ─── Recherche de match ──────────────────────────────────────────────────
    // Retourne la liste des candidats {text, url} — Python choisit (exact match
    // ou résolution IA) puis renavigue directement via bridge.navigate(url).

    async function searchMatch(equipe1) {
      await _waitForPreloaderGone();
      const SEARCH_INPUT_SELS = [
        // Refonte Stake constatée le 2026-12-23 : placeholder "Recherche Stake.com"
        // (au lieu de "Rechercher sur Stake...") -- plus aucun match trouvé avant ça.
        'input[data-testid="search"]',
        'input[placeholder*="Recherche Stake"]',
        'input.game-search__input',
        '[class*="game-search__input"]',
        'input[placeholder*="Rechercher sur Stake"]',
        'input[placeholder*="Search"]',
      ];
      const findInput = () => firstVisible(SEARCH_INPUT_SELS);

      await sleep(500);
      let input = findInput();

      if (!input) {
        for (const sel of ['[data-testid="top-search"]', 'button[data-testid*="search"]',
          '[class*="search-icon"]', '[class*="game-search"]']) {
          const btns = Array.from(document.querySelectorAll(sel));
          for (const btn of btns) {
            dispatchClick(btn);
            await sleep(400);
            input = findInput();
            if (input) break;
          }
          if (input) break;
        }
      }

      // Refonte UI Stake constatée le 2026-10-28 : les sélecteurs data-testid/class
      // ci-dessus ne matchent plus rien (0 résultat vérifié en DOM), le bouton loupe
      // réel n'a ni testid ni class reconnaissable -- seulement aria-label="Rechercher"
      // (ou "Search" en UI anglaise). Pas pris par le fallback générique ci-dessous, qui
      // ignore explicitement tout bouton portant un aria-label.
      if (!input) {
        const byAria = Array.from(document.querySelectorAll('button[aria-label]')).find((b) => {
          const a = (b.getAttribute('aria-label') || '').toLowerCase();
          return a.includes('recherch') || a.includes('search');
        });
        if (byAria) {
          dispatchClick(byAria);
          await sleep(400);
          input = findInput();
        }
      }

      if (!input) {
        const SKIP_TESTID = new Set(['coin-toggle', 'wallet', 'user-dropdown-toggle', 'left-sidebar-close']);
        const SKIP_ARIA = new Set(['Toggle Notifications Widget', 'Open Dropdown', 'Toggle Sidebar']);
        const all = Array.from(document.querySelectorAll('button'));
        for (const b of all) {
          const r = b.getBoundingClientRect();
          if (r.x <= 0 || r.y < 0 || r.y > 80 || r.width <= 0) continue;
          const tid = b.getAttribute('data-testid') || '';
          const aria = b.getAttribute('aria-label') || '';
          if (SKIP_TESTID.has(tid) || SKIP_ARIA.has(aria)) continue;
          if (tid || aria) continue;
          let p = b.parentElement;
          while (p) {
            if (p.tagName === 'SECTION') { dispatchClick(b); break; }
            p = p.parentElement;
          }
        }
        await sleep(400);
        input = findInput();
      }

      if (!input) return { found: false, candidates: [] };

      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;

      // La recherche s'ouvre dans une fenêtre posée PAR-DESSUS la page sport, dont
      // les dizaines de matchs restent dans le DOM : on ne lit que cette fenêtre
      // ([data-testid="top-search"]), sinon ces matchs sans rapport seraient pris pour
      // des résultats (constaté le 2026-12-23 : Fulham-Brighton proposé pour Al Ahli-
      // Al Nassr). Fenêtre introuvable = aucun candidat : mieux vaut rater un pari que
      // miser sur un autre match.
      function _searchRoot() {
        const root = input.closest('[data-testid="top-search"]');
        if (!root) console.warn('[searchMatch] fenêtre de recherche introuvable -- aucun candidat lu');
        return root || document.createElement('div');
      }

      function _scrapeCandidates() {
        const found = [];
        const seen = new Set();
        for (const link of Array.from(_searchRoot().querySelectorAll("a[href*='/sports/']"))) {
          if (link.offsetParent === null) continue;
          const href = (link.getAttribute('href') || '').split('?')[0];
          const text = (link.textContent || '').trim();
          if (!href || seen.has(href)) continue;
          const parts = href.replace(/\/$/, '').split('/');
          if (parts.length < 7) continue; // URL de match = au moins 7 segments
          if (parts[parts.length - 1] === 'sgm') continue; // raccourci "pari multiple", pas la page du match
          seen.add(href);
          const absolute = href.startsWith('http') ? href : (location.origin + href);
          found.push({ text, url: absolute });
        }
        return found;
      }

      async function _typeAndCollect(query, maxMs = 8000) {
        input.focus();
        // Vide le champ et laisse le dropdown se réinitialiser AVANT de taper
        // la nouvelle requête -- une 2e recherche avec un texte différent sur
        // le même champ (sans jamais le vider) peut rester bloquée sur les
        // résultats de la 1ère recherche (constaté le 2026-11-13, pari combiné
        // #1004 : après une 1ère recherche "Pays Bas", chercher "Ecosse"
        // renvoyait de façon stable 2 résultats sans rapport ("Ecosse -
        // Australie", "Coupe d'Ecosse"), identiques à ceux d'une requête
        // "Macédoine du Nord" juste après -- signe que le dropdown n'avait
        // jamais vraiment pris en compte la nouvelle frappe).
        if (input.value) {
          setter.call(input, '');
          input.dispatchEvent(new Event('input', { bubbles: true }));
          await sleep(300);
        }
        setter.call(input, query);
        input.dispatchEvent(new Event('input', { bubbles: true }));

        // Repli "Paris Sportifs" si présent (bascule l'onglet de résultats) -- retenté
        // pendant le polling ci-dessous, le bouton peut n'apparaître qu'après les
        // premiers résultats.
        let tabClicked = false;

        // Polling au lieu d'un sleep(900) fixe suivi d'un scrape unique -- un rendu
        // plus lent que 900ms (charge réseau, plusieurs onglets Stake pilotés en
        // parallèle par le bridge) faisait scraper un DOM pas encore à jour et
        // retournait 0 candidat alors que le match apparaissait l'instant d'après
        // (constaté le 2026-11-08 : "Estrela vs Benfica" en échec répété côté bot,
        // alors que le même lien était présent et visible en quelques centaines de
        // ms lors d'une recherche manuelle). On réessaie toutes les 250ms jusqu'à
        // trouver un candidat ou expiration de maxMs (ramené de 18s à 8s le 2026-12-23 :
        // le chargement est attendu avant, et la recherche répond en 1-2s ; relevé de 8s le
        // 2026-11-10, toujours insuffisant d'après retour utilisateur -- le loader
        // du site tournait encore au moment de l'abandon. Généreux plutôt que
        // d'itérer petit à petit : sans coût sur le cas rapide puisqu'on sort dès
        // qu'un résultat apparaît, seul le cas lent en profite).
        const deadline = Date.now() + maxMs;
        let found = [];
        await sleep(250); // laisser le DOM quitter l'état pré-frappe avant le 1er scrape
        while (Date.now() < deadline) {
          if (!tabClicked) {
            for (const btn of Array.from(_searchRoot().querySelectorAll('button'))) {
              if ((btn.textContent || '').toLowerCase().includes('paris sportifs')) {
                dispatchClick(btn);
                tabClicked = true;
                await sleep(200);
                break;
              }
            }
          }
          found = _scrapeCandidates();
          if (found.length > 0) break;
          await sleep(250);
        }
        return found;
      }

      let candidates = await _typeAndCollect(equipe1);

      // Repli : certains noms de joueurs tennis extraits "Nom Prénom" (ex: "Humbert
      // Ugo") ne remontent aucun résultat sur la recherche Stake (constaté le
      // 2026-10-28 -- "Humbert Ugo" → 0 résultat, "Humbert" seul → trouvé), alors que
      // le nom complet fonctionne en saisie manuelle réelle (événements clavier
      // caractère par caractère, pas un seul 'input' synthétique). Repli sur le
      // premier mot NON-article (ex: "Le Havre" → "Havre", pas "Le" -- constaté le
      // 2026-10-30, "Le" seul ne retrouve pas le bon match) plutôt que de dépendre
      // du timing de saisie.
      const STOPWORDS = new Set(['le', 'la', 'les', 'l', 'un', 'une', 'des', 'de', 'du',
        'al', 'fc', 'kk', 'bc', 'ac', 'as', 'sc', 'cf']); // "Al Nassr FC" -> "Nassr", pas "Al"
      function _meaningfulWord(s) {
        const words = (s || '').trim().split(/\s+/);
        return words.find((w) => !STOPWORDS.has(w.toLowerCase())) || words[0];
      }

      let keyWord = _meaningfulWord(equipe1);
      if (candidates.length === 0 && keyWord && keyWord !== equipe1) {
        candidates = await _typeAndCollect(keyWord, 5000);
      }

      // Repli : la recherche Stake semble mettre en cache un résultat vide pour une
      // chaîne exacte (constaté le 2026-10-30 -- "Havre" → 0 résultat de façon
      // répétée et stable, alors que "havre"/"HAVRE"/"Havr" trouvent le même match
      // instantanément). Rejouer avec une casse différente change la clé de cache
      // sans changer le sens de la recherche.
      if (candidates.length === 0) {
        const lastTry = keyWord || equipe1;
        const altCase = lastTry.toLowerCase() === lastTry ? lastTry.toUpperCase() : lastTry.toLowerCase();
        if (altCase && altCase !== lastTry) {
          candidates = await _typeAndCollect(altCase, 5000);
        }
      }

      return { found: candidates.length > 0, candidates };
    }

    // ─── Cotes / sélection — Draw No Bet (Handicap X (0)) ───────────────────

    function _findDnbOutcomeTexts() {
      const spans = Array.from(document.querySelectorAll('span'));
      const dnbSpan = spans.find((s) => {
        const t = (s.textContent || '').trim().toLowerCase();
        return t.includes('remboursé si match nul') || t.includes('draw no bet');
      });
      if (!dnbSpan) return null;
      let container = dnbSpan;
      for (let i = 0; i < 10; i++) {
        container = container.parentElement;
        if (!container) break;
        const btns = Array.from(container.querySelectorAll('[data-testid="fixture-outcome"]'));
        if (btns.length >= 2) return btns;
      }
      return null;
    }

    function _dedupeByFirstLine(btns) {
      const seenK = new Set(); const unique = [];
      for (const b of btns) {
        const k = (b.textContent || '').trim().split('\n')[0].trim().toLowerCase();
        if (!seenK.has(k)) { seenK.add(k); unique.push(b); }
      }
      return unique;
    }

    function getDnbOdds(teamIdx) {
      const btns = _findDnbOutcomeTexts();
      if (!btns) return { found: false, odds: null };
      const unique = _dedupeByFirstLine(btns);
      const idx = teamIdx - 1;
      if (idx >= unique.length) return { found: false, odds: null };
      const parts = (unique[idx].textContent || '').trim().split('\n');
      for (const p of parts) {
        const v = parseFloat(p.replace(',', '.'));
        if (!Number.isNaN(v) && v > 1.01 && v < 200) return { found: true, odds: v };
      }
      return { found: false, odds: null };
    }

    function clickDnbOutcome(teamIdx) {
      const btns = _findDnbOutcomeTexts();
      if (!btns) return { clicked: false };
      const unique = _dedupeByFirstLine(btns);
      const btn = unique[teamIdx - 1];
      if (!btn) return { clicked: false };
      btn.scrollIntoView({ behavior: 'instant', block: 'center' });
      btn.click();
      return { clicked: true };
    }

    // ─── Cotes / sélection — marchés "table à 2 colonnes" (tennis) ──────────
    // Couvre Handicap de sets/jeux, Total de jeux (global ou par joueur) : Stake
    // affiche ces marchés en table à 2 colonnes (joueur 1/joueur 2, ou Plus de/
    // Moins de), chaque bouton ne contenant QUE la valeur + la cote (ex: "1.5
    // 1,70"), jamais le nom de la colonne. La recherche par label
    // (clickOutcomeByLabel) ne peut donc jamais matcher ces marchés. Constaté le
    // 2026-10-28 sur "Set handicap" / "Jeux handicap" / "Total jeux" / "Djokovic,
    // Novak total jeux".
    //
    // marketLabel : texte EXACT de l'en-tête de section (marchés à nom fixe :
    //   "Set handicap", "Jeux handicap", "Total jeux", "1st set - total jeux").
    // marketSubstrings : liste de sous-chaînes devant TOUTES apparaître dans
    //   l'en-tête (marchés à nom dynamique contenant le nom du joueur, ex:
    //   ["humbert", "total jeux"] → trouve "Humbert, Ugo total jeux" même si le
    //   nom extrait côté bot ("Humbert Ugo") ne correspond pas exactement à
    //   l'affichage Stake ("Humbert, Ugo")).

    async function _findMarketContainer(marketLabel, marketSubstrings, root) {
      // Rendu async avec attente du splash-screen + polling le 2026-11-12 --
      // jusque-là une SEULE lecture synchrone du DOM, sans la moindre patience
      // (contrairement à _findPlayerStatContainer, corrigé le 2026-11-10) :
      // retour utilisateur direct sur un handicap de jeux tennis ("Handicap 2
      // (+4.5)") introuvable alors que le marché était bel et bien affiché sur
      // Stake -- "il n'a même pas pris le temps de chercher". Ce chemin couvre
      // Handicap de sets/jeux, Total Asiatique, etc. (tout sauf les props joueur).
      await _waitForPreloaderGone();
      // Clic proactif AVANT toute recherche (pas en repli après coup) -- sur
      // l'onglet SGM, si une mauvaise occurrence (autre marché) est trouvée
      // en premier avant que la bonne section soit montée, la recherche
      // s'arrête dessus sans jamais tenter le clic (constaté le 2026-11-12,
      // même famille de bug que _findPlayerStatContainer ci-dessous). No-op
      // silencieux si le libellé n'existe pas sur cette page/sport.
      await _clickCategoryChip('Buts');
      root = root || document.body;
      // matchFn prend l'ÉLÉMENT (pas juste son texte) depuis le 2026-11-12 : sur
      // l'onglet Bet Builder ("Pari Multiple sur un Même Match"), un total par
      // équipe affiche le nom d'équipe et "Total" sur deux lignes/éléments
      // SÉPARÉS au lieu d'un seul libellé combiné comme sur la page marché
      // standard ("Boston Celtics total (prolongations incluses)" -- un seul
      // leaf) -- confirmé par Steeven sur le match Italie-France (bet #995,
      // jambe "France total +0.5 but" introuvable alors que le marché est bien
      // affiché). On exige le 1er substring (le plus spécifique -- nom
      // d'équipe/joueur) sur le propre texte du leaf, puis on tolère que les
      // autres substrings soient juste à proximité (jusqu'à 3 ancêtres) plutôt
      // que sur ce même leaf.
      const matchFn = marketSubstrings
        ? (el) => {
            const own = (el.textContent || '').trim().toLowerCase();
            const first = marketSubstrings[0].toLowerCase();
            if (!own.includes(first)) return false;
            const rest = marketSubstrings.slice(1).map((s) => s.toLowerCase());
            if (!rest.length) return true;
            let ctx = el;
            for (let i = 0; i < 4 && ctx; i++) {
              const ctxText = (ctx.textContent || '').toLowerCase();
              if (rest.every((s) => ctxText.includes(s))) return true;
              ctx = ctx.parentElement;
            }
            return false;
          }
        : (el) => (el.textContent || '').trim().toLowerCase() === (marketLabel || '').toLowerCase();

      // Tags à exclure des candidats -- <title>/<style>/<link> etc. ont
      // children.length===0 (pas d'enfant ÉLÉMENT) donc passent le filtre
      // "leaf", et leur texte peut contenir n'importe quel mot par coïncidence
      // (ex: <title>"Italie vs France | Stake"</title> matche le substring
      // "france") -- constaté le 2026-11-12, bet #995 : faux positif sur
      // <title> a fait remonter le climb jusqu'à <html> (TOUT le document),
      // ramenant les boutons de TOUS les marchés de la page au lieu d'un seul.
      const _EXCLUDE_TAGS = new Set(['SCRIPT', 'STYLE', 'LINK', 'TITLE', 'META', 'NOSCRIPT', 'HEAD']);
      const attempt = () => {
        const all = Array.from(root.querySelectorAll('*'));
        const headerEl = all.find((el) => el.children.length === 0 && !_EXCLUDE_TAGS.has(el.tagName) && matchFn(el));
        if (!headerEl) return null;
        let container = headerEl;
        for (let i = 0; i < 10 && container; i++) {
          if (container.querySelectorAll('[data-testid="fixture-outcome"]').length >= 2) break;
          container = container.parentElement;
        }
        // Garde-fou : un container qui finit par englober TOUT le document
        // (remontée jusqu'à <body>/<html> sans jamais trouver de conteneur
        // plus étroit) n'est pas un vrai marché -- mieux vaut échouer
        // proprement que ramener des dizaines de boutons sans rapport.
        if (!container || container === document.body || container === document.documentElement) return null;
        const outcomeBtns = Array.from(container.querySelectorAll('[data-testid="fixture-outcome"]'));
        if (outcomeBtns.length < 2) return null;

        const headerOwnText = (headerEl.textContent || '').trim().toLowerCase();
        const SKIP = new Set([headerOwnText, 'table', 'tout', 'tous']);
        const headers = [];
        for (const el of container.querySelectorAll('*')) {
          if (el.children.length !== 0 || el.closest('button')) continue;
          const t = (el.textContent || '').trim();
          if (!t || SKIP.has(t.toLowerCase()) || /^-?\d/.test(t)) continue; // valeur numérique = pas un en-tête
          headers.push(t);
          if (headers.length === 2) break;
        }
        if (headers.length < 2) return null;
        return { headers, outcomeBtns, container };
      };

      // Polling 18s (même durée que _findPlayerStatContainer) -- le marché peut
      // mettre du temps à se rendre sur une connexion lente, sans que rien ne le
      // signale visuellement une fois le splash-screen parti.
      const deadline = Date.now() + 18000;
      let result = null;
      while (Date.now() < deadline) {
        result = attempt();
        if (result) break;
        await sleep(300);
      }
      return result;
    }

    // Scope la recherche d'un marché au conteneur d'UN joueur (ex: props
    // combinés "Points + Assists + Rebonds") -- sans ça, _findMarketContainer
    // chercherait la 1ère occurrence du libellé de marché sur TOUTE la page,
    // qui peut appartenir à un AUTRE joueur partageant le même type de prop
    // (constaté le 2026-11-02 : les deux équipes ont souvent les mêmes
    // catégories de props). Le conteneur `[data-testid="players"] > ... >
    // .secondary-accordion.level-2` d'un joueur regroupe déjà TOUTES ses
    // props (vérifié : 42 boutons pour un seul joueur) -- même technique de
    // remontée par nombre de fixture-outcome que _findMarketContainer.
    // Vrai si `text` désigne le joueur cherché : tous les mots du nom de famille,
    // et (si le prénom est connu) un AUTRE mot de même initiale -- sans ça,
    // "Johnson" suffisait à parier sur un homonyme du match (2026-12-23).
    function _isPlayer(text, playerSubstrings, playerFirst) {
      const words = _normWords(text);
      const last = (playerSubstrings || []).flatMap((s) => _normWords(s));
      if (!last.length || !last.every((w) => words.includes(w))) return false;
      const first = _normWords(playerFirst || '')[0];
      if (!first) return true;
      return words.some((w) => !last.includes(w) && w[0] === first[0] && w.length > 0);
    }

    // Statistiques "de base" d'un libellé, FR/EN confondus -- deux libellés ne
    // désignent le même marché que si ces ensembles sont identiques. Le score
    // par mots communs seul acceptait "Points + Rebonds" pour "rebonds" quand
    // la ligne simple s'appelle "Rebounds" ou manque (2026-12-23).
    function _statKey(words) {
      const w = new Set(words);
      const has = (...l) => l.some((x) => w.has(x));
      const k = [];
      if (has('trois', 'threes', 'three') || (has('tirs', 'paniers') && has('points', 'pts'))) k.push('3pts');
      else if (has('points', 'point', 'pts')) k.push('points');
      if (has('rebonds', 'rebond', 'rebounds')) k.push('rebonds');
      if (has('passes', 'passe', 'assists', 'assist')) k.push('passes');
      if (has('blocks', 'contres', 'contre')) k.push('contres');
      if (has('steals', 'interceptions', 'interception')) k.push('interceptions');
      if (has('turnovers', 'pertes', 'balles')) k.push('pertes');
      if (k.length && has('quart', 'quarter')) k.push('quart');
      if (k.length && has('mi', 'moitie', 'half')) k.push('mi-temps');
      return k.join('+');
    }

    function _statScore(statTokens, text) {
      const words = _normWords(text);
      const a = _statKey(statTokens || []);
      const b = _statKey(words);
      if (a !== b) return 0;
      return a ? 1 : _diceScore(statTokens || [], words);
    }

    // Remonte du nom du joueur jusqu'à SA section dépliée ; null si repliée
    // (ne déborde jamais sur la section d'un autre joueur).
    function _playerSection(headerEl) {
      let el = headerEl;
      for (let i = 0; i < 8 && el; i++) {
        if (el.querySelectorAll('.header').length > 1) return null;
        if (el.querySelectorAll('[data-testid="fixture-outcome"]').length >= 2) return el;
        el = el.parentElement;
      }
      return null;
    }

    // Seuil affiché sur une ligne de prop joueur : menu déroulant, sinon un
    // nombre seul en ",5"/".5" hors bouton de cote. null si illisible.
    function _rowLine(row) {
      const num = (t) => (/^\d+(?:[.,]\d+)?$/.test(t) ? parseFloat(t.replace(',', '.')) : null);
      // Deux menus par ligne (mobile caché + bureau) : ils doivent concorder.
      const btns = Array.from(row.querySelectorAll('.dropdown button'));
      if (btns.length) {
        const v = new Set(btns.map((b) => num((b.textContent || '').trim())));
        return v.size === 1 ? [...v][0] : null;
      }
      const vals = Array.from(row.querySelectorAll('*'))
        .filter((e) => e.children.length === 0 && !e.closest('[data-testid="fixture-outcome"]'))
        .map((e) => (e.textContent || '').trim()).filter((t) => /^\d+[.,]5$/.test(t)).map(num);
      return new Set(vals).size === 1 ? vals[0] : null;
    }

    // Met la ligne sur le seuil demandé et le CONFIRME. false = ne pas parier.
    // Le bouton n'affiche que "Plus de 1,82" : sans ce contrôle, on pariait sur
    // le seuil affiché par défaut, quel que soit celui du ticket (2026-12-23).
    async function _ensureLine(row, value) {
      if (!Number.isFinite(value)) return false;
      const ok = () => { const l = _rowLine(row); return l !== null && Math.abs(l - value) < 0.01; };
      if (ok()) return true;
      const toggle = Array.from(row.querySelectorAll('.dropdown button')).find((b) => b.offsetParent !== null);
      if (!toggle) return false;
      dispatchClick(toggle);
      let opt = null;
      for (let i = 0; i < 10 && !opt; i++) {
        await sleep(200);
        opt = Array.from(document.querySelectorAll('.dropdown-scroll-content button')).find((b) => {
          const t = (b.textContent || '').trim().replace(',', '.');
          return /^\d+(\.\d+)?$/.test(t) && Math.abs(parseFloat(t) - value) < 0.01;
        }) || null;
      }
      if (!opt) { dispatchClick(toggle); return false; }
      dispatchClick(opt);
      for (let i = 0; i < 15; i++) {
        await sleep(200);
        if (ok()) { await sleep(400); return ok(); }
      }
      return false;
    }

    // Vrai si le joueur a sa propre fiche dépliable ([data-testid="players"]).
    function _playerCardVisible(playerSubstrings, playerFirst) {
      return Array.from(document.querySelectorAll('[data-testid="players"] *'))
        .some((e) => e.children.length === 0 && _isPlayer(e.textContent, playerSubstrings, playerFirst));
    }

    // Ouvre l'onglet "Props du Joueur" et attend la fiche du joueur. Évite les
    // 18s perdues à chercher une rubrique de statistique qui n'existe pas sur
    // les pages NBA (3 fois par pari, ~54s, constaté le 2026-12-23). false =
    // pas de fiche (ex: football) : l'appelant garde l'ancienne recherche.
    async function _openPlayerCards(playerSubstrings, playerFirst) {
      await _waitForPreloaderGone();
      const start = Date.now();
      let tabSeenAt = 0;
      while (Date.now() - start < 12000) {
        if (_playerCardVisible(playerSubstrings, playerFirst)) return true;
        const tab = document.querySelector('[data-testid="tab-playerProps"]');
        if (tab) {
          if (!tabSeenAt) tabSeenAt = Date.now();
          if (tab.getAttribute('data-state') !== 'on') tab.click();
          if (Date.now() - tabSeenAt > 7000) return false;
        } else if (Date.now() - start > 4000 && document.querySelector('[data-testid="fixture-outcome"]')) {
          return false;
        }
        await sleep(300);
      }
      return false;
    }

    async function _findPlayerStatContainer(playerSubstrings, statTokens, playerFirst) {
      await _waitForPreloaderGone();
      // Scope la recherche du nom de joueur aux conteneurs [data-testid="players"]
      // (un par équipe) -- SANS ça, une recherche sur tout `document` peut tomber
      // sur un AUTRE widget de la page qui mentionne aussi le joueur, ex: le
      // panneau de stats live Sportradar ("sr-lmt-plus-..." -- leader de passes
      // affiché hors du contexte pari) -- constaté le 2026-11-08 sur un match NFL
      // (Washington Commanders @ Los Angeles Rams, "Stafford" trouvé dans ce
      // panneau AVANT la vraie section props, 0 bouton d'issue dans son
      // ascendance -> échec silencieux malgré le marché bel et bien présent plus
      // loin dans le DOM). Repli sur `document` si ce conteneur n'existe pas
      // (sport/page sans panneau de stats live, comportement inchangé).
      //
      // Un même joueur peut apparaître dans PLUSIEURS marchés distincts (ex:
      // "Buteur pendant le match" ET "Tirs cadrés du joueur" listent tous les
      // deux "Michael Olise") -- prendre la PREMIÈRE occurrence trouvée au
      // hasard menait à scorer les mauvais en-têtes contre statTokens et
      // abandonner alors que le bon marché existait bien ailleurs sur la page
      // (constaté le 2026-11-12, bet #995). Quand plusieurs occurrences
      // existent, on départage par le nombre de statTokens présents dans le
      // contexte proche (jusqu'à 6 ancêtres) de chacune.
      const matchFn = () => {
        const scopes = Array.from(document.querySelectorAll('[data-testid="players"]'));
        const roots = scopes.length ? scopes : [document];
        const candidates = [];
        for (const root of roots) {
          const all = Array.from(root.querySelectorAll('*'));
          for (const el of all) {
            if (el.children.length === 0 && !el.closest('[class*="sr-lmt"]')
                && _isPlayer(el.textContent, playerSubstrings, playerFirst)) {
              candidates.push(el);
            }
          }
        }
        if (!candidates.length) return null;
        if (candidates.length === 1 || !statTokens || !statTokens.length) return candidates[0];
        let best = candidates[0];
        let bestScore = -1;
        for (const cand of candidates) {
          let ctx = cand;
          let score = 0;
          for (let i = 0; i < 6 && ctx; i++) {
            const ctxText = (ctx.textContent || '').toLowerCase();
            const hit = statTokens.filter((t) => ctxText.includes(t.toLowerCase())).length;
            if (hit > score) score = hit;
            ctx = ctx.parentElement;
          }
          if (score > bestScore) { bestScore = score; best = cand; }
        }
        return best;
      };

      // Polling au lieu d'un sleep(1000) fixe suivi d'un essai unique -- un
      // chargement à froid (première navigation vers CE match) peut prendre plus
      // de 1000ms à hydrater (constaté le 2026-11-08 : échec intermittent avec le
      // délai fixe sur une page fraîchement chargée, succès systématique dès que
      // le DOM a eu le temps d'apparaître -- même famille de bug que
      // _bridge_search_match, cf. _typeAndCollect). On réessaie toutes les 300ms
      // jusqu'à trouver le joueur ou expiration d'un timeout de 18s (relevé de 8s
      // le 2026-11-10, encore insuffisant d'après retour utilisateur -- le loader
      // du site tournait encore à l'abandon), en cliquant l'onglet "Props du
      // Joueur" (une seule fois -- les props n'étant rendues que sous cet onglet,
      // cf. 2026-11-02) dès qu'il est présent et pas déjà actif.
      // Clic proactif AVANT toute recherche (pas en repli après coup) -- sur
      // l'onglet SGM, il n'y a pas de tab-playerProps : les props joueur
      // n'apparaissent dans le DOM qu'après avoir cliqué ce filtre de
      // catégorie. Un clic tardif (après avoir déjà trouvé une MAUVAISE
      // occurrence du joueur, ex: le marché Buteur qui le liste aussi) arrive
      // trop tard -- la boucle s'arrête dès la 1ère correspondance trouvée,
      // avant même d'atteindre le clic de repli (constaté le 2026-11-12, bet
      // #995 : "Olise" trouvé en 13ms dans le marché Buteur, abandon avant
      // que "Joueurs" soit jamais cliqué). No-op silencieux si absent.
      if (!_playerCardVisible(playerSubstrings, playerFirst)) await _clickCategoryChip('Joueurs');

      let headerEl = null;
      let clickCount = 0;
      const headerDeadline = Date.now() + 18000;
      const t0 = Date.now();
      while (Date.now() < headerDeadline) {
        headerEl = matchFn();
        if (headerEl) break;
        // Re-clique tant que l'onglet n'est pas confirmé actif (data-state="on"),
        // pas une seule fois -- un premier clic trop tôt (bouton pas encore
        // interactif pendant l'hydratation SPA) peut ne pas "prendre", et sans
        // retenter on reste bloqué à poller un onglet jamais vraiment activé
        // (constaté le 2026-11-09 : tabClicked=true mais joueur introuvable après
        // les 8s complètes de polling -- le clic initial n'avait probablement rien
        // fait). Idempotent sur un onglet déjà actif (role="radio", reclique = no-op).
        const propsTab = document.querySelector('[data-testid="tab-playerProps"]');
        if (propsTab && propsTab.getAttribute('data-state') !== 'on') {
          propsTab.click();
          clickCount++;
        }
        await sleep(300);
      }
      if (!headerEl) {
        console.warn(`[_findPlayerStatContainer] joueur "${playerSubstrings.join(' ')}" introuvable après ${Date.now() - t0}ms de polling (clics onglet: ${clickCount})`);
        return null;
      }
      console.log(`[_findPlayerStatContainer] joueur trouvé après ${Date.now() - t0}ms: "${headerEl.textContent.trim().slice(0, 60)}"`);

      let container = _playerSection(headerEl);
      if (container && container.querySelectorAll('[data-testid="fixture-outcome"]').length >= 2) {
        console.log(`[_findPlayerStatContainer] conteneur déjà ouvert, ${container.querySelectorAll('[data-testid="fixture-outcome"]').length} boutons`);
        return container;
      }

      // Accordéon de props repliè par défaut (constaté le 2026-11-02 : aucun
      // bouton monté dans le DOM tant que la section du joueur n'est pas
      // ouverte -- contrairement à "Total Asiatique"/marchés classiques,
      // toujours rendus). Le header cliquable est l'ancêtre `.header.rounded`,
      // 4 niveaux au-dessus du nom du joueur (vérifié par inspection manuelle) ;
      // walk-up générique jusqu'à un ancêtre cliquable plausible, par sécurité
      // si Stake change la profondeur exacte.
      let header = headerEl;
      for (let i = 0; i < 6 && header; i++) {
        if ((header.className || '').toString().includes('header')) break;
        header = header.parentElement;
      }
      if (!header) {
        console.warn('[_findPlayerStatContainer] aucun ancêtre "header" trouvé pour déplier -- conteneur retourné sans boutons');
        return container;
      }
      header.click();
      // Polling au lieu d'un sleep(1000) fixe -- même raison que ci-dessus
      // (relevé à 18s le 2026-11-10, même motif).
      const expandDeadline = Date.now() + 18000;
      const t1 = Date.now();
      while (Date.now() < expandDeadline) {
        container = _playerSection(headerEl);
        if (container && container.querySelectorAll('[data-testid="fixture-outcome"]').length >= 2) break;
        await sleep(300);
      }
      const finalCount = container ? container.querySelectorAll('[data-testid="fixture-outcome"]').length : -1;
      console.log(`[_findPlayerStatContainer] après clic accordéon + ${Date.now() - t1}ms : ${finalCount} boutons trouvés`);
      return container;
    }


    // Normalise un texte en liste de mots (accents retirés) pour le scoring
    // par recouvrement ci-dessous.
    function _normWords(s) {
      const ascii = (s || '').toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '');
      return ascii.match(/[a-z]+/g) || [];
    }

    // Coefficient de Dice (2×intersection / somme des tailles) entre deux
    // ensembles de mots -- favorise naturellement un en-tête dont TOUS les mots
    // correspondent (score 1.0) sur un en-tête plus large qui ne fait que
    // contenir une partie des mots en commun (score < 1.0), sans dictionnaire
    // de traduction : fonctionne tel quel entre "tirs a trois points reussis"
    // et l'en-tête Stake "Tirs à trois points réussis" (score 1.0) tout en
    // écartant correctement "Points" seul (score 0.4) malgré le mot "points"
    // partagé -- contrairement à une recherche par sous-chaîne, qui les
    // confondait (constaté le 2026-11-02 : "tirs à trois points" matchait à
    // tort "Points").
    function _diceScore(wordsA, wordsB) {
      const setA = new Set(wordsA);
      const setB = new Set(wordsB);
      let overlap = 0;
      for (const w of setA) if (setB.has(w)) overlap++;
      const total = setA.size + setB.size;
      return total ? (2 * overlap) / total : 0;
    }

    // Cherche la SECTION de catégorie de stat (ex: "Tirs cadrés du joueur
    // (incl. prolongations)") plutôt que le joueur d'abord -- ce header est
    // UNIQUE et partagé par TOUS les joueurs de cette stat, alors que le nom
    // d'un joueur peut apparaître dans PLUSIEURS marchés différents (Buteur,
    // Tirs, Tirs cadrés...) -- chercher le joueur en premier risque de tomber
    // sur la MAUVAISE occurrence et de ne jamais trouver le bon header en
    // scannant seulement sa ligne (trop étroite, cf. commentaire plus bas).
    // Constaté le 2026-11-12, bet #995 : le conteneur "déjà ouvert" trouvé en
    // partant du joueur ne contenait aucun texte lié à statTokens, abandon.
    async function _findStatCategoryContainer(statTokens, root) {
      await _waitForPreloaderGone();
      // Sans ce clic, la section (ex: "Tirs cadrés du joueur") n'est jamais
      // montée dans le DOM sur l'onglet SGM -- contrairement à
      // _findPlayerStatContainer (ancien chemin de repli), cette fonction ne
      // le faisait pas elle-même, donc échouait TOUJOURS en premier essai
      // (constaté le 2026-11-12 : catégorie introuvable, repli déclenché à
      // chaque fois alors que le but de cette fonction est d'éviter le repli).
      await _clickCategoryChip('Joueurs');
      root = root || document.body;
      const _EXCLUDE_TAGS = new Set(['SCRIPT', 'STYLE', 'LINK', 'TITLE', 'META', 'NOSCRIPT', 'HEAD']);
      const attempt = () => {
        const all = Array.from(root.querySelectorAll('*'));
        let best = null;
        let bestScore = 0;
        for (const el of all) {
          if (el.children.length !== 0 || _EXCLUDE_TAGS.has(el.tagName) || el.closest('button')) continue;
          const t = (el.textContent || '').trim();
          if (!t) continue;
          const score = _statScore(statTokens, t);
          if (score > bestScore) { bestScore = score; best = el; }
        }
        if (!best || bestScore < 0.34) return null;
        let container = best;
        for (let i = 0; i < 10 && container; i++) {
          if (container.querySelectorAll('[data-testid="fixture-outcome"]').length >= 2) break;
          container = container.parentElement;
        }
        if (!container || container === document.body || container === document.documentElement) return null;
        return container;
      };
      const deadline = Date.now() + 18000;
      let result = null;
      while (Date.now() < deadline) {
        result = attempt();
        if (result) break;
        await sleep(300);
      }
      return result;
    }

    // Bouton cliquable d'une ligne de stat. Issue suspendue par Stake au seuil du
    // ticket : on essaie le seuil +1, puis -1, sinon "pari_indisponible" (règle de
    // Steeven, 2026-12-23). Le seuil retenu est remonté à Python (_tableLine) pour
    // que le suivi enregistre le pari réellement joué.
    async function _pickLineOutcome(container, nameLower, value) {
      const btns = () => Array.from(container.querySelectorAll('[data-testid="fixture-outcome"]'));
      const pick = () => btns().find((b) => !b.disabled
        && (b.textContent || '').trim().toLowerCase().startsWith(nameLower)) || null;
      if (!(await _ensureLine(container, value))) {
        _tableFail = `seuil_non_confirme (affiche ${_rowLine(container)})`;
        return null;
      }
      let btn = pick();
      if (btn) { _tableLine = value; return btn; }
      if (!btns().some((b) => b.disabled || /suspend/i.test(b.textContent || ''))) {
        _tableFail = 'marche_introuvable';
        return null;
      }
      for (const v of [value + 1, value - 1]) {
        if (v <= 0 || !(await _ensureLine(container, v))) continue;
        btn = pick();
        if (btn) {
          console.warn(`[_pickLineOutcome] seuil ${value} suspendu -> ${v}`);
          _tableLine = v;
          return btn;
        }
      }
      _tableFail = 'pari_indisponible';
      return null;
    }

    async function _findTableMarketButton(args) {
      _tableFail = null;
      _tableLine = null;
      const { marketLabel, marketSubstrings, targetName, handicapValue, playerSubstrings, playerFirst, statTokens } = args || {};

      // Props joueur (combinés "Points + Assists + Rebonds" ou simples "Points",
      // "Passes décisives", etc.) -- scope la recherche au conteneur du joueur
      // d'abord (sans ça, on prendrait la 1ère occurrence du libellé sur TOUTE
      // la page, qui peut appartenir à l'AUTRE joueur partageant la même
      // catégorie de prop, constaté le 2026-11-02). Catégorie identifiée par
      // recouvrement de mots (statTokens, extraits de `intitule` côté Python)
      // contre les VRAIS en-têtes présents dans la section du joueur -- pas de
      // dictionnaire de traduction FR/EN figé (Stake mélange les langues selon
      // le marché, ex: "Rebounds" seul mais "Points + Rebonds" en combiné,
      // "Passes décisives" seul mais "Assists" en combiné -- aucune règle fiable
      // trouvée). Contrairement à Total Asiatique (en-têtes "Plus de"/"Moins de"
      // SÉPARÉS au-dessus de plusieurs lignes numérotées), ces marchés à une
      // seule ligne n'ont pas d'en-tête de colonne distinct -- "Plus de"/"Moins
      // de" sont directement DANS le texte du bouton -- recherche directe par
      // texte de bouton, pas par handicapValue (absent du texte ici).
      if (playerSubstrings) {
        console.log(`[_findTableMarketButton] recherche prop joueur: playerSubstrings=${JSON.stringify(playerSubstrings)} statTokens=${JSON.stringify(statTokens)} targetName="${targetName}" handicapValue=${handicapValue}`);

        // Approche "catégorie d'abord" (prioritaire) : le header de stat (ex:
        // "Tirs cadrés du joueur") est UNIQUE et partagé par tous les joueurs,
        // alors que le NOM d'un joueur peut apparaître dans plusieurs marchés
        // différents (Buteur, Tirs, Tirs cadrés...) -- chercher le joueur
        // d'abord risque de tomber sur la mauvaise occurrence et de scanner
        // une ligne trop étroite pour jamais trouver le bon en-tête (constaté
        // le 2026-11-12, bet #995 : conteneur "déjà ouvert" sans aucun texte
        // lié à statTokens à proximité).
        let container = null;
        const hasCards = await _openPlayerCards(playerSubstrings, playerFirst);
        const categoryContainer = hasCards ? null : await _findStatCategoryContainer(statTokens);
        if (categoryContainer) {
          const all = Array.from(categoryContainer.querySelectorAll('*'));
          const playerLeaf = all.find((el) => el.children.length === 0
            && _isPlayer(el.textContent, playerSubstrings, playerFirst));
          if (playerLeaf) {
            let c = playerLeaf;
            for (let i = 0; i < 8 && c; i++) {
              if (c.querySelectorAll('[data-testid="fixture-outcome"]').length >= 2) break;
              c = c.parentElement;
            }
            // Rejette si le climb remonte jusqu'à catégorieContainer lui-même
            // (contiendrait TOUS les joueurs, pas que le nôtre -- risque de
            // cliquer le bouton d'un autre joueur).
            if (c && c !== categoryContainer) {
              console.log(`[_findTableMarketButton] catégorie+joueur trouvés directement: "${categoryContainer.textContent.trim().slice(0, 60)}" / "${playerLeaf.textContent.trim()}"`);
              container = c;
            }
          } else {
            console.warn('[_findTableMarketButton] catégorie trouvée mais joueur introuvable dedans -- repli joueur-d\'abord');
          }
        }

        // Repli : ancien chemin joueur-d'abord (utile pour les marchés
        // combinés "Points + Assists + Rebonds" où l'en-tête de stat n'est pas
        // une section séparée mais une sous-ligne DANS la ligne du joueur,
        // cf. 2026-11-02 -- toujours valide pour ce cas).
        if (!container) {
          const playerRoot = await _findPlayerStatContainer(playerSubstrings, statTokens, playerFirst);
          if (!playerRoot) {
            _tableFail = 'joueur_introuvable';
            console.warn('[_findTableMarketButton] playerRoot introuvable -- abandon');
            return null;
          }
          const all = Array.from(playerRoot.querySelectorAll('*'));
          let best = null;
          let bestScore = 0;
          const candidates = [];
          for (const el of all) {
            if (el.children.length !== 0 || el.closest('button')) continue;
            const t = (el.textContent || '').trim();
            if (!t || /^les\s+\d|^plus\s+de$|^moins\s+de$|^-?\d/i.test(t)) continue;
            const score = _statScore(statTokens, t);
            if (score > 0) candidates.push(`"${t}"=${score.toFixed(2)}`);
            if (score > bestScore) { bestScore = score; best = el; }
          }
          console.log(`[_findTableMarketButton] meilleur en-tête (repli): "${best ? best.textContent.trim() : null}" score=${bestScore.toFixed(2)} (candidats>0: ${candidates.slice(0, 8).join(', ') || 'aucun'})`);
          if (!best || bestScore < 0.34) {
            _tableFail = 'statistique_introuvable';
            console.warn(`[_findTableMarketButton] score trop bas (${bestScore.toFixed(2)} < 0.34) -- abandon`);
            return null;
          }
          let c = best;
          for (let i = 0; i < 10 && c; i++) {
            if (c.querySelectorAll('[data-testid="fixture-outcome"]').length >= 2) break;
            c = c.parentElement;
          }
          if (!c) {
            console.warn('[_findTableMarketButton] aucun conteneur à >=2 boutons trouvé en remontant depuis le meilleur en-tête');
            return null;
          }
          container = c;
        }

        const nameLower = (targetName || '').toLowerCase();
        const _outcomes = () => Array.from(container.querySelectorAll('[data-testid="fixture-outcome"]'));
        // Lignes "Plus de"/"Moins de" : une seule ligne de stat, au bon seuil,
        // sinon on refuse (jamais de pari sur un seuil non confirmé).
        const _isLineRow = () => _outcomes().some((b) => /^(plus|moins) de/i.test((b.textContent || '').trim()))
          || (/^(plus|moins) de/.test(nameLower) && _rowLine(container) !== null
            && _outcomes().every((b) => /suspend/i.test(b.textContent || '')));
        if (_isLineRow()) {
          if (_outcomes().length > 2) {
            _tableFail = 'plusieurs_lignes';
            console.warn('[_findTableMarketButton] plusieurs lignes dans le conteneur -- abandon');
            return null;
          }
          return await _pickLineOutcome(container, nameLower, handicapValue);
        }
        const outcomeBtns = _outcomes();
        let found = outcomeBtns.find((b) => (b.textContent || '').trim().toLowerCase().startsWith(nameLower)) || null;
        // Repli "N+" -- certains marchés joueur (ex: "Tirs cadrés du joueur",
        // buts marqués) n'ont AUCUN bouton "Plus de"/"Moins de" : seulement des
        // seuils "1+", "2+", "3+" par ligne (même convention que le marché
        // buteur, cf. _PLAYER_SCORER_RE côté Python) -- constaté le 2026-11-12
        // sur bet #995 (Michael Olise, tirs cadrés), où "Plus de 0.5" ne
        // matchait jamais alors que "1+" (strictement équivalent : au moins 1)
        // était bien affiché. "Moins de" n'a pas d'équivalent direct dans ce
        // format (pas de bouton "under"), non géré ici.
        if (!found && nameLower === 'plus de' && Number.isFinite(handicapValue)) {
          const nPlus = `${Math.floor(handicapValue + 0.5)}+`;
          found = outcomeBtns.find((b) => (b.textContent || '').trim().toLowerCase().startsWith(nPlus.toLowerCase())) || null;
        }
        console.log(`[_findTableMarketButton] boutons dispo: [${outcomeBtns.map(b => `"${b.textContent.trim()}"`).join(', ')}] -- cherché "${nameLower}" -> ${found ? 'TROUVÉ: "' + found.textContent.trim() + '"' : 'NON TROUVÉ'}`);
        return found;
      }

      console.log(`[_findTableMarketButton] recherche marché table: marketLabel=${JSON.stringify(marketLabel)} marketSubstrings=${JSON.stringify(marketSubstrings)} targetName="${targetName}" handicapValue=${handicapValue}`);
      const parsed = await _findMarketContainer(marketLabel, marketSubstrings);
      if (!parsed) {
        console.warn('[_findTableMarketButton] _findMarketContainer introuvable -- abandon');
        return null;
      }
      const { headers, outcomeBtns } = parsed;
      console.log(`[_findTableMarketButton] conteneur table trouvé, en-têtes=${JSON.stringify(headers)} boutons=[${outcomeBtns.map(b => `"${b.textContent.trim()}"`).join(', ')}]`);
      const name = (targetName || '').trim();
      const firstWord = name.split(/\s+/)[0].toLowerCase();
      let colIndex = headers.findIndex((h) => h.toLowerCase().includes(firstWord));
      if (colIndex === -1) {
        colIndex = headers.findIndex((h) => h.toLowerCase().includes(name.toLowerCase())
          || name.toLowerCase().includes(h.toLowerCase()));
      }
      if (colIndex === -1) return null;
      const numCols = headers.length;
      for (let i = colIndex; i < outcomeBtns.length; i += numCols) {
        const txt = (outcomeBtns[i].textContent || '').trim();
        const m = txt.match(/^(-?\d+(?:[.,]\d+)?)/);
        if (m && Math.abs(parseFloat(m[1].replace(',', '.')) - handicapValue) < 0.01) return outcomeBtns[i];
      }
      return null;
    }

    // Dernier motif d'abandon, remonté à Python pour que l'échec soit lisible
    // dans le journal du bot.
    let _tableFail = null;
    let _tableLine = null; // seuil réellement retenu (peut différer du ticket)

    function _btnOdds(btn) {
      const parts = (btn.textContent || '').trim().split(/\s+/);
      const odds = parseFloat((parts[parts.length - 1] || '').replace(',', '.'));
      return Number.isNaN(odds) ? null : odds;
    }

    async function getHandicapSetGameOdds(args) {
      const btn = await _findTableMarketButton(args);
      if (!btn) return { found: false, odds: null, reason: _tableFail || 'marche_introuvable' };
      const odds = _btnOdds(btn);
      return odds === null ? { found: false, odds: null } : { found: true, odds, line: _tableLine };
    }

    async function clickHandicapSetGameOutcome(args) {
      const btn = await _findTableMarketButton(args);
      if (!btn) return { clicked: false, reason: _tableFail };
      const odds = _btnOdds(btn);
      btn.scrollIntoView({ behavior: 'instant', block: 'center' });
      dispatchClick(btn);
      return { clicked: true, line: _tableLine, odds };
    }

    // ─── Cotes / sélection — marché standard (recherche par label) ──────────
    // searchLabels: tableau de variantes de texte à chercher (déjà résolues côté
    // Python via BetLabelsDB / IA) — le premier bouton dont le marché parent
    // contient une des variantes est choisi.

    function _marketText(el) {
      const market = el.closest('[class*="market"], [class*="Market"], [class*="bet"]');
      return market ? (market.textContent || '') : '';
    }

    // Texte de recherche d'un bouton d'issue : son PROPRE texte en priorité (ex:
    // "Djokovic, Novak 1,27" -- le nom ET la cote sont dans le bouton lui-même sur
    // la UI Stake actuelle), complété par le texte d'un ancêtre "market" s'il existe
    // (ancienne UI / autres layouts). _marketText seul ne suffit plus depuis la
    // refonte Stake du 2026-10-28 : plus aucune classe "market"/"bet" dans l'arbre
    // ancêtre des boutons d'issue, donc _marketText renvoie '' et AUCUN label ne
    // matchait jamais (constaté sur "Vainqueur" -- V1/V2 systématiquement en échec).
    function _outcomeSearchText(el) {
      return `${(el.textContent || '')} ${_marketText(el)}`.toLowerCase();
    }

    // Textes des boutons d'issue VISIBLES sur la page, pour un éventuel fallback
    // IA côté Python (_ai_resolve_outcome, cf. StakeScraper.py) quand aucune
    // variante de label ne correspond -- ajouté le 2026-11-12, "limite connue v1"
    // documentée dans StakeScraper.py mais jamais comblée jusqu'ici. Dédupliqué et
    // plafonné (une page peut avoir des centaines de boutons de cotes) pour ne pas
    // alourdir inutilement le prompt IA ni la réponse bridge.
    function _visibleOutcomeCandidates(maxCount = 60) {
      const btns = Array.from(document.querySelectorAll(
        "button[class*='outcome'], [class*='odd'], [class*='Odd'], [class*='price'], [data-test*='odd']"));
      const seen = new Set();
      const out = [];
      for (const b of btns) {
        if (b.offsetParent === null) continue;
        const t = (b.textContent || '').trim();
        if (!t || seen.has(t)) continue;
        seen.add(t);
        out.push(t);
        if (out.length >= maxCount) break;
      }
      return out;
    }

    function getOddsByLabel(searchLabels) {
      const labelsLower = searchLabels.map((s) => s.toLowerCase());
      const els = Array.from(document.querySelectorAll(
        "[class*='odd'], [class*='Odd'], [class*='price'], [data-test*='odd']"));
      for (const el of els) {
        const searchText = _outcomeSearchText(el);
        if (labelsLower.some((l) => searchText.includes(l))) {
          // El peut maintenant être le bouton entier ("Djokovic, Novak 1,27") --
          // ne garder que le DERNIER nombre du texte, pas tout parseFloat() dessus
          // (qui échoue dès qu'il y a un nom avant la cote, cf. _outcomeSearchText).
          const parts = (el.textContent || '').trim().split(/\s+/);
          const v = parseFloat((parts[parts.length - 1] || '').replace(',', '.'));
          if (!Number.isNaN(v) && v > 1.01 && v < 200) return { found: true, odds: v };
        }
      }
      return { found: false, odds: null, candidates: _visibleOutcomeCandidates() };
    }

    function clickOutcomeByLabel(searchLabels, noReset) {
      const labelsLower = searchLabels.map((s) => s.toLowerCase());
      // Vider le betslip AVANT de cliquer (évite reset post-clic) -- sauté pour une
      // jambe de combiné multi-matchs (noReset=true), où les sélections précédentes
      // doivent rester dans le betslip.
      if (!noReset) {
        const reset = document.querySelector('[data-testid="reset-betslip"]');
        if (reset) reset.click();
      }
      const btns = Array.from(document.querySelectorAll(
        "button[class*='outcome'], [class*='odd'], [class*='Odd'], [class*='price'], [data-test*='odd']"));
      for (const btn of btns) {
        const searchText = _outcomeSearchText(btn);
        if (labelsLower.some((l) => searchText.includes(l))) {
          dispatchClick(btn);
          return { clicked: true };
        }
      }
      return { clicked: false, candidates: _visibleOutcomeCandidates() };
    }

    // ─── Combiné multi-matchs (accumulateur "classique", matchs différents) ──
    // Contrairement au Same Game Multi (même match), Stake construit AUTOMATIQUEMENT
    // une section "Pari multiple" (combiné) dans le betslip dès que 2+ sélections de
    // matchs DIFFÉRENTS y sont ajoutées sans reset entre les deux -- validé le
    // 2026-10-28 par inspection manuelle (clic sur un match, navigation vers un
    // second match, clic sur une sélection : le betslip affiche alors "Pari combiné
    // à 2 sélections" avec sa PROPRE mise, distincte des paris simples). Chaque
    // jambe est ajoutée séparément depuis Python (navigate vers le match, puis appel
    // à addComboLeg) -- ce module ne gère qu'UNE jambe à la fois, pas l'ensemble.

    function resetBetslip() {
      const reset = document.querySelector('[data-testid="reset-betslip"]');
      if (reset) reset.click();
      return { reset: !!reset };
    }

    async function addComboLeg(args) {
      const { searchLabels, dnbTeamIdx, handicapMarket } = args || {};
      if (dnbTeamIdx) return clickDnbOutcome(dnbTeamIdx);
      if (handicapMarket) return await clickHandicapSetGameOutcome(handicapMarket);
      return clickOutcomeByLabel(searchLabels || [], true);
    }

    async function confirmCombo(args) {
      const { mise, dryRun } = args || {};
      // Laisse le temps à la section "Pari multiple" de se (re-)rendre après le clic
      // sur la 2e jambe (appel séparé depuis Python, juste après addComboLeg) --
      // sans cette pause, _waitMiseInput pouvait tomber sur un DOM pas encore à jour
      // (constaté le 2026-10-29 : mise_input_not_found malgré les 2 jambes ajoutées).
      // Délai initial et timeout de retry augmentés le 2026-11-04 : un vrai combo
      // (Galatasaray + Man United, compétitions différentes) a de nouveau échoué en
      // mode réel malgré ce fix -- non reproduit sur 3 tentatives avec d'autres
      // matchs (toujours trouvé du premier coup), donc probablement un ralentissement
      // ponctuel plutôt qu'un bug déterministe, mais marge de sécurité élargie par
      // précaution plutôt que de laisser échouer un combo réel sur un simple délai.
      await sleep(1500);
      const miseInput = await _waitMiseInput(12000);
      if (!miseInput) return { success: false, error: 'mise_input_not_found' };
      // Le 1er input-bet-amount du betslip est celui de la section "Pari multiple"
      // (combiné) -- elle se rend AVANT la section "Paris simples" (vérifié en DOM,
      // même ordre que l'affichage visuel). Les paris simples individuels restent à
      // mise vide et ne sont donc pas inclus au clic sur "Parier" (Stake ne place que
      // les entrées dont la mise est renseignée).
      miseInput.scrollIntoView({ behavior: 'instant', block: 'center' });
      _setInputValue(miseInput, mise);
      await sleep(600);

      if (dryRun) {
        console.log('[Stake combo] 🧪 dry-run — combiné NON confirmé (simulation)');
        return { success: true, simulated: true };
      }

      await sleep(400);
      const btn = document.querySelector('[data-testid="betSlip-place-bets-button"]');
      if (btn && !btn.disabled) {
        btn.click();
        await sleep(2000);
        return { success: true };
      }
      return { success: false, error: 'confirm_button_unavailable' };
    }

    // ─── Saisie de la mise + confirmation (pari simple) ─────────────────────

    async function _waitMiseInput(timeoutMs = 8000) {
      const sels = ['[data-testid="input-bet-amount"]', 'input[type="number"][class*="spacing"]', 'input[type="number"]'];
      const start = Date.now();
      while (Date.now() - start < timeoutMs) {
        const el = firstVisible(sels);
        if (el) return el;
        await sleep(500);
      }
      return null;
    }

    function _setInputValue(el, value) {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      el.focus();
      setter.call(el, '');
      el.dispatchEvent(new Event('input', { bubbles: true }));
      setter.call(el, String(value));
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
    }

    async function placeBet(args) {
      const { searchLabels, mise, dnbTeamIdx, handicapMarket, dryRun } = args || {};
      let clicked = false;
      let candidates;
      let table = {}; // seuil/cote réellement cliqués (marché à seuil)
      if (dnbTeamIdx) {
        clicked = clickDnbOutcome(dnbTeamIdx).clicked;
      } else if (handicapMarket) {
        const t = await clickHandicapSetGameOutcome(handicapMarket);
        clicked = t.clicked;
        table = { line: t.line, line_odds: t.odds, reason: t.reason };
      } else {
        const r = clickOutcomeByLabel(searchLabels || []);
        clicked = r.clicked;
        candidates = r.candidates;
      }
      // Candidats remontés (cf. clickOutcomeByLabel) pour un éventuel fallback IA
      // côté Python (_ai_resolve_outcome) -- utile seulement sur le chemin par
      // label (DNB/handicapMarket ont leur propre structure, pas de candidats
      // comparables ici).
      if (!clicked) return { success: false, error: 'outcome_not_found', candidates, ...table };

      await sleep(900);
      // Pour DNB : vider betslip puis re-cliquer (Stake peut reset le 1er clic)
      if (dnbTeamIdx) {
        const reset = document.querySelector('[data-testid="reset-betslip"]');
        if (reset) { reset.click(); await sleep(800); }
        await sleep(300);
        clickDnbOutcome(dnbTeamIdx);
      }

      const miseInput = await _waitMiseInput();
      if (miseInput && mise != null) {
        miseInput.scrollIntoView({ behavior: 'instant', block: 'center' });
        _setInputValue(miseInput, mise);
        await sleep(600);
      }

      await sleep(500);

      if (dryRun) {
        console.log('[Stake] 🧪 dry-run — pari NON confirmé (simulation)');
        return { success: true, simulated: true, ...table };
      }

      const btn = document.querySelector('[data-testid="betSlip-place-bets-button"]');
      if (btn && !btn.disabled) {
        btn.click();
        await sleep(2000);
        return { success: true, ...table };
      }
      return { success: false, error: 'confirm_button_unavailable' };
    }

    // ─── Same Game Multi ("Pari Multiple sur un Même Match") ────────────────
    // combinedLegs: [{ searchLabels: [variantes...] }, ...] déjà résolues côté Python.

    async function _fetchSgmButtons() {
      for (let i = 0; i < 8; i++) {
        let btns = Array.from(document.querySelectorAll('[data-testid="fixture-outcome"]'));
        if (!btns.length) btns = Array.from(document.querySelectorAll('.market button.outcome'));
        if (!btns.length) btns = Array.from(document.querySelectorAll("button[class*='outcome']"));
        if (btns.length) return btns;
        await sleep(500);
      }
      return [];
    }

    async function placeSameGameMulti(args) {
      const { combinedLegs, mise, dryRun } = args || {};

      // Repart toujours de "Tout" avant la 1ère jambe -- un appel PRÉCÉDENT
      // (même pari retenté, ou pari précédent sur le même match) peut avoir
      // laissé le filtre de catégorie sur "Buts"/"Joueurs", masquant des
      // marchés comme "Double chance" dont la 1ère jambe peut avoir besoin.
      await _clickCategoryChip('Tout');

      // 1. Onglet SGM -- clic réel + vérification + retry (constaté le 2026-11-01 :
      // dispatchClick (MouseEvent synthétique) sur cet onglet est intermittent, comme
      // "Ajouter un pari" plus bas ("vrai clic nécessaire, état Svelte") -- sans
      // vérifier aria-selected après coup, un clic silencieusement ignoré laissait
      // la page sur l'onglet "Marchés" standard : les jambes cliquaient alors de
      // VRAIS boutons (même data-testid="fixture-outcome" sur les deux onglets),
      // donnant l'illusion que tout fonctionnait, jusqu'à l'étape "Ajouter un pari"
      // (propre à l'onglet SGM) introuvable -- ressemblait à tort à un refus Stake
      // pour cause de marchés corrélés.
      function _sgmTabSelected() {
        // "tab-customPlayerProps" depuis la refonte Stake de décembre 2026
        const el = document.querySelector('[data-testid="tab-customPlayerProps"], [data-testid="tab-customBet"]');
        return !!el && el.getAttribute('aria-pressed') === 'true';
      }
      let sgmClicked = _sgmTabSelected();
      for (let i = 0; i < 6 && !sgmClicked; i++) {
        let clickedOne = false;
        for (const sel of ['[data-testid="tab-customPlayerProps"]', '[data-testid="tab-customBet"]', 'button[data-testid*="customBet"]']) {
          const btns = Array.from(document.querySelectorAll(sel));
          if (btns.length) { btns[0].click(); clickedOne = true; break; }
        }
        if (!clickedOne) {
          for (const btn of Array.from(document.querySelectorAll('button'))) {
            const t = (btn.textContent || '').toLowerCase();
            if (t.includes('pari multiple sur un même match') || t.includes('same game')) {
              btn.click(); clickedOne = true; break;
            }
          }
        }
        await sleep(700);
        sgmClicked = _sgmTabSelected();
      }
      if (!sgmClicked) {
        return { success: false, error: 'sgm_tab_not_selected', selectionsClicked: 0, legResults: [] };
      }
      await sleep(500);

      // 2. Sélectionner chaque jambe
      let selectionsClicked = 0;
      const legResults = [];
      for (const leg of (combinedLegs || [])) {
        // Marché "table à 2 colonnes" (Total, Handicap de sets/jeux) -- même
        // onglet "Pari Multiple" que les marchés simples, donc _findTableMarketButton
        // (conçu pour la page match standard) fonctionne ici aussi tel quel.
        // Clé en snake_case (pas camelCase) : contrairement aux autres actions,
        // service_worker.js transmet le tableau combined_legs tel quel depuis
        // Python, sans renommer les clés internes de chaque jambe.
        const legHandicapMarket = leg.handicapMarket || leg.handicap_market;
        if (legHandicapMarket) {
          const btn = await _findTableMarketButton(legHandicapMarket);
          if (btn) {
            btn.scrollIntoView({ behavior: 'instant', block: 'center' });
            await sleep(350);
            dispatchClick(btn);
            selectionsClicked++;
            legResults.push({ type: 'table', clicked: true, line: _tableLine });
            await sleep(700);
          } else {
            console.warn('[Stake SGM] sélection table non trouvée:', legHandicapMarket);
            legResults.push({ type: 'table', clicked: false, reason: _tableFail });
          }
          continue;
        }

        // leg.searchLabels || leg.search_labels : comme handicapMarket plus haut,
        // service_worker.js transmet combined_legs tel quel depuis Python (snake_case
        // non renommé) -- lire uniquement searchLabels (camelCase) faisait échouer
        // TOUTE jambe non-table-market en silence (clicked=false, aucune exception),
        // ce qui ressemblait à tort à un problème de résolution de nom d'équipe
        // (constaté le 2026-11-01 : V1+V2 → 0/2, V1+Total/V2+Total → 1/2 à chaque
        // fois, seule la jambe handicap_market -- déjà en double-clé -- passait).
        const legSearchLabels = leg.searchLabels || leg.search_labels;
        const labelsLower = (legSearchLabels || []).map((s) => s.toLowerCase());
        let btns = await _fetchSgmButtons();
        let clicked = false;
        for (const btn of btns) {
          const lbl = (btn.textContent || '').trim().toLowerCase().split('\n')[0].trim();
          if (labelsLower.some((v) => lbl.includes(v))) {
            btn.scrollIntoView({ behavior: 'instant', block: 'center' });
            await sleep(350);
            btn.click();
            clicked = true;
            selectionsClicked++;
            await sleep(700);
            break;
          }
        }
        if (!clicked) {
          console.warn('[Stake SGM] sélection non trouvée:', legSearchLabels);
        }
        legResults.push({ type: 'search', clicked, labels: legSearchLabels });
      }

      // Exige TOUTES les jambes, pas seulement "au moins 2" -- un SGM à 3
      // jambes où seulement 2 sont cliquées n'est PAS le pari demandé (marché
      // différent, cote différente) : le placer quand même serait un pari
      // silencieusement incorrect. Bug réel trouvé le 2026-11-12 (bet #995) :
      // un combo à 2/3 jambes a été accepté comme "succès" avec de l'argent
      // réel, la cote reportée étant celle du combo à 3 jambes attendu (donc
      // fausse) puisque ce chemin ne revérifie jamais la cote réelle du combo
      // partiel sur Stake.
      const totalLegs = (combinedLegs || []).length;
      if (selectionsClicked < totalLegs) {
        return { success: false, error: 'not_enough_selections', selectionsClicked, legResults };
      }

      await sleep(1000);

      // 3. "Ajouter un pari" -- retry loop : juste après le dernier clic, Stake
      // recalcule la cote combinée et peut re-render le bouton avec un léger délai
      // (un scan immédiat trouve parfois 0 bouton, constaté le 2026-11-01). Match
      // EXACT du texte (trim), pas une sous-chaîne -- un bouton englobant/accordéon
      // contient aussi "Ajouter un pari" en sous-chaîne (ex: "Cotes Totales : 2,32
      // ... Ajouter un pari") et serait cliqué en premier par un simple .includes(),
      // sans jamais soumettre le vrai pari (ajouterClicked restait vrai à tort).
      let ajouterBtn = null;
      let debugCandidates = [];
      for (let i = 0; i < 16 && !ajouterBtn; i++) {
        const candidates = Array.from(document.querySelectorAll('button')).filter(
          (b) => (b.textContent || '').trim().toLowerCase() === 'ajouter un pari'
        );
        if (candidates.length) { ajouterBtn = candidates[0]; break; }
        debugCandidates = Array.from(document.querySelectorAll('button'))
          .filter((b) => (b.textContent || '').toLowerCase().includes('ajouter'))
          .map((b) => ({ text: (b.textContent || '').trim().slice(0, 80), disabled: b.disabled }));
        await sleep(500);
      }
      if (!ajouterBtn) {
        return { success: false, error: 'add_bet_button_not_found', selectionsClicked, legResults, debugCandidates };
      }
      if (ajouterBtn.disabled) {
        // Bouton trouvé mais désactivé -- distinct de not_enough_selections pour
        // savoir si c'est le clic qui échoue ou une règle Stake (sélections jugées
        // incompatibles/corrélées) qui bloque CE combo précis.
        return { success: false, error: 'add_bet_button_disabled', selectionsClicked, legResults };
      }
      // Cote totale affichée à côté du bouton (null si illisible) : celle du ticket
      // est fausse dès qu'une jambe est jouée à un autre seuil.
      let totalOdds = null;
      for (let e = ajouterBtn.parentElement, i = 0; e && i < 4 && totalOdds === null; i++, e = e.parentElement) {
        const m = (e.textContent || '').match(/cotes?\s*totales?\s*:?\s*(\d+[.,]\d+)/i);
        if (m) totalOdds = parseFloat(m[1].replace(',', '.'));
      }
      ajouterBtn.click(); // vrai clic nécessaire (état Svelte)
      await sleep(2200);

      // 4. Mise dans le betslip
      let miseInput = null;
      for (let i = 0; i < 20; i++) {
        await sleep(500);
        const sels = ['[data-testid="input-bet-amount"]', 'input[type="number"][placeholder="0.00"]', 'input[type="number"]'];
        for (const sel of sels) {
          const candidates = Array.from(document.querySelectorAll(sel)).filter((el) => {
            const ph = (el.getAttribute('placeholder') || '').toLowerCase();
            return !ph.includes('recherch') && !ph.includes('search');
          });
          if (candidates.length) { miseInput = candidates[0]; break; }
        }
        if (miseInput) break;
      }
      if (!miseInput) return { success: false, error: 'mise_input_not_found', selectionsClicked };

      miseInput.scrollIntoView({ behavior: 'instant', block: 'center' });
      await sleep(300);
      _setInputValue(miseInput, mise);
      await sleep(700);

      if (dryRun) {
        console.log(`[Stake SGM] 🧪 dry-run — pari NON confirmé (simulation, ${selectionsClicked} sélections)`);
        return { success: true, simulated: true, selectionsClicked, legResults, totalOdds };
      }

      // 5. "Parier"
      let parierClicked = false;
      for (let attempt = 0; attempt < 5 && !parierClicked; attempt++) {
        for (const btn of Array.from(document.querySelectorAll('button'))) {
          if ((btn.textContent || '').trim().toLowerCase() === 'parier') {
            btn.scrollIntoView({ behavior: 'instant', block: 'center' });
            await sleep(300);
            if (btn.disabled) break;
            btn.click();
            parierClicked = true;
            break;
          }
        }
        if (!parierClicked) await sleep(1000);
      }

      if (parierClicked) {
        await sleep(2500);
        return { success: true, selectionsClicked, legResults, totalOdds };
      }
      return { success: false, error: 'confirm_button_unavailable', selectionsClicked };
    }

    window._martingale = {
      __site: 'stake',
      getState,
      searchMatch,
      getDnbOdds,
      clickDnbOutcome,
      getHandicapSetGameOdds,
      clickHandicapSetGameOutcome,
      getOddsByLabel,
      clickOutcomeByLabel,
      placeBet,
      placeSameGameMulti,
      resetBetslip,
      addComboLeg,
      confirmCombo,
    };

    console.log('[Stake] window._martingale créé ✓ (build 2026-11-09-22h50)');
  } catch (e) {
    console.error('[Stake] ERREUR:', e);
  }
})();
