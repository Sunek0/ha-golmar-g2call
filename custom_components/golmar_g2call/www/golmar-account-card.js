/*
 * Golmar G2Call+ · tarjeta de cuenta (golmar-account-card)
 *
 * Una tarjeta = todas las puertas de la cuenta: arriba, el vídeo de la puerta
 * elegida; abajo, una fila por puerta con «Ver» y los botones que la abren.
 * Solo hay un visionado a la vez (el monitor no admite más): al ver otra puerta
 * se suelta la anterior. Antes de pulsar «Ver» solo se enseña la última imagen
 * que ya tuviera la cámara, que no abre el monitor.
 *
 * El reproductor es el `ha-camera-stream` de Home Assistant (WebRTC, sonido y
 * micrófono). Las puertas se descubren solas: todas las cámaras de la integración
 * que traen la lista de botones de apertura.
 *
 *   type: custom:golmar-account-card
 *   name: Portero                  # opcional: el título pequeño de arriba
 *   doors: [camera.golmar_portal]  # opcional: qué puertas y en qué orden
 *   confirm: true                  # pedir una segunda pulsación para abrir
 *   max_seconds: 90                # el monitor corta el vídeo a los 90 s
 */
(() => {
  const CARD = "golmar-account-card";
  const EDITOR = "golmar-account-card-editor";
  const DOMAIN = "golmar_g2call";
  const ASPECT = 352 / 288; // la imagen del monitor
  const ARM_MS = 4000; // tiempo para confirmar una apertura
  const DONE_MS = 3000; // cuánto se queda el «Abierta»
  const LOAD_MS = 8000; // espera al reproductor de Home Assistant

  const TEXT = {
    es: {
      eyebrow: "Golmar G2Call+",
      live: "En vivo",
      last_image: "Última imagen",
      no_image: "Sin imagen todavía",
      view: "Ver",
      stop: "Parar",
      sound_on: "Activar el sonido",
      sound_off: "Silenciar",
      talk: "Hablar",
      talk_off: "Dejar de hablar",
      talk_https: "Para hablar hace falta abrir Home Assistant por HTTPS",
      talk_denied: "El navegador no deja usar el micrófono",
      expand: "Abrir en grande",
      connecting: "Conectando…",
      ended: "Visionado terminado",
      open: "Abrir",
      sure: "¿Seguro?",
      press_again: "Pulsa otra vez",
      opening: "Abriendo…",
      opened: "Abierta",
      locks: "cerraduras",
      unavailable: "No disponible",
      no_player: "No se pudo cargar el reproductor: se abre en grande",
      stream_failed: "No hay vídeo ahora mismo",
      no_doors: "No hay puertas de Golmar G2Call+",
      open_failed: "No se pudo abrir",
    },
    en: {
      eyebrow: "Golmar G2Call+",
      live: "Live",
      last_image: "Last picture",
      no_image: "No picture yet",
      view: "View",
      stop: "Stop",
      sound_on: "Turn sound on",
      sound_off: "Mute",
      talk: "Talk",
      talk_off: "Stop talking",
      talk_https: "Talking needs Home Assistant over HTTPS",
      talk_denied: "The browser does not allow the microphone",
      expand: "Open larger",
      connecting: "Connecting…",
      ended: "Viewing ended",
      open: "Open",
      sure: "Sure?",
      press_again: "Press again",
      opening: "Opening…",
      opened: "Opened",
      locks: "locks",
      unavailable: "Unavailable",
      no_player: "Could not load the player: opening it larger",
      stream_failed: "No video right now",
      no_doors: "No Golmar G2Call+ doors",
      open_failed: "Could not open",
    },
  };

  const ICON = {
    play: "mdi:play",
    stop: "mdi:stop",
    sound_on: "mdi:volume-off",
    sound_off: "mdi:volume-high",
    talk: "mdi:microphone-off",
    talk_off: "mdi:microphone",
    expand: "mdi:arrow-expand",
    door: "mdi:door-closed",
    live: "mdi:video",
    open: "mdi:door-open",
    no_video: "mdi:video-off-outline",
  };

  /** El nombre de una entidad sin el del dispositivo ("Golmar G2Call+ Portal" -> "Portal"). */
  function entityLabel(hass, entityId) {
    const state = hass.states[entityId];
    const full = (state && state.attributes.friendly_name) || entityId;
    const entity = hass.entities && hass.entities[entityId];
    const device = entity && hass.devices && hass.devices[entity.device_id];
    const name = device && (device.name_by_user || device.name);
    if (name && full.startsWith(name)) {
      return full.slice(name.length).trim() || full;
    }
    return full;
  }

  /** Lo que distingue una cerradura de otra: el 2 de "Portal (cerradura 2)". */
  function lockTag(doorTitle, lockLabel, index) {
    const rest = lockLabel.startsWith(doorTitle) ? lockLabel.slice(doorTitle.length) : lockLabel;
    const digits = rest.match(/\d+/);
    return digits ? digits[0] : String(index + 1);
  }

  /** Las cámaras de puerta de la integración, sin la de la última imagen (no abre nada). */
  function discoverIds(hass, cache) {
    const entities = hass.entities;
    if (entities && cache.entities === entities) return cache.ids;
    let ids = [];
    if (entities) {
      ids = Object.keys(entities).filter(
        (id) => id.startsWith("camera.") && entities[id].platform === DOMAIN
      );
    }
    if (!ids.length) {
      // Sin registro con la plataforma: vale cualquier cámara que traiga sus botones.
      ids = Object.keys(hass.states).filter((id) => id.startsWith("camera."));
    }
    if (entities) {
      cache.entities = entities;
      cache.ids = ids;
    }
    return ids;
  }

  /** Las puertas que enseña la tarjeta: las de la configuración o, si no, las descubiertas. */
  function listDoors(hass, config, cache = {}) {
    const configured = Array.isArray(config.doors) && config.doors.length > 0;
    const ids = configured ? config.doors : discoverIds(hass, cache);
    const doors = [];
    for (const id of ids) {
      const camera = hass.states[id];
      const found = camera && camera.attributes && camera.attributes.open_buttons;
      if (!configured && !Array.isArray(found)) continue;
      const title = entityLabel(hass, id);
      const buttons = (Array.isArray(found) ? found : []).map((buttonId, index) => {
        const label = entityLabel(hass, buttonId);
        return { id: buttonId, label, tag: lockTag(title, label, index) };
      });
      const channel = camera && camera.attributes ? Number(camera.attributes.channel) : NaN;
      doors.push({ id, title, buttons, channel: Number.isFinite(channel) ? channel : 1e9 });
    }
    if (!configured) {
      doors.sort((a, b) => a.channel - b.channel || a.title.localeCompare(b.title));
    }
    return doors;
  }

  /** Espera al `ha-camera-stream`, que Home Assistant solo carga cuando algo lo usa. */
  async function loadPlayer() {
    if (customElements.get("ha-camera-stream")) return true;
    try {
      const helpers = await window.loadCardHelpers?.();
      // Crear una tarjeta de imagen basta para que el panel cargue el reproductor.
      helpers?.createCardElement({ type: "picture-entity", entity: "camera.golmar_loader" });
    } catch (_err) {
      /* se intenta igualmente: puede que ya esté cargándose */
    }
    const timeout = new Promise((resolve) => setTimeout(resolve, LOAD_MS, false));
    const ready = customElements.whenDefined("ha-camera-stream").then(() => true);
    return Promise.race([ready, timeout]);
  }

  const STYLE = `
    :host { display: block; container-type: inline-size; }
    ha-card {
      --ds-r: 22px; --ds-ok: 52, 211, 153; --ds-warn: 251, 191, 36; --ds-bad: 248, 113, 113;
      --ds-fg: var(--primary-text-color, #fff);
      --ds-fg2: color-mix(in srgb, var(--primary-text-color, #fff) 72%, transparent);
      --ds-line: rgba(var(--rgb-primary-text-color, 255, 255, 255), 0.12);
      --ds-soft: rgba(var(--rgb-primary-text-color, 255, 255, 255), 0.06);
      position: relative; overflow: hidden; padding: 6px; border-radius: 28px;
      display: flex; flex-direction: column; gap: 6px; font-variant-numeric: tabular-nums;
      background:
        radial-gradient(90% 60% at 0% 0%, rgba(var(--ds-ok), 0.10), transparent 60%),
        radial-gradient(90% 60% at 100% 0%, rgba(var(--ds-ok), 0.08), transparent 60%),
        var(--ha-card-background, var(--card-background-color, #1c1c1c));
    }
    [hidden] { display: none !important; }
    button { font: inherit; color: inherit; -webkit-tap-highlight-color: transparent; }
    button:focus-visible { outline: 2px solid rgb(var(--ds-ok)); outline-offset: 2px; }

    /* ---- Vídeo: siempre sobre fondo oscuro, también con un tema claro ---- */
    .hero {
      position: relative; overflow: hidden; border-radius: var(--ds-r); color: #fff;
      aspect-ratio: ${ASPECT}; background: #000;
      background: radial-gradient(ellipse 72% 60% at 56% 100%, #3b4654 0%, #1a1e25 58%, #0e0f13 100%);
    }
    .hero > * { position: absolute; }
    .hero .fill { inset: 0; width: 100%; height: 100%; }
    .hero img.fill { object-fit: contain; }
    .stream ha-camera-stream { display: block; width: 100%; height: 100%; }
    .shade { inset: 0; pointer-events: none;
      background: linear-gradient(rgba(10, 11, 15, 0.72), transparent 42%),
                  linear-gradient(transparent 72%, rgba(10, 11, 15, 0.55)); }
    .holder { inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center;
              gap: 8px; opacity: 0.7; text-align: center; padding: 16px; font-size: 13px; }
    .holder ha-icon { --mdc-icon-size: 34px; }
    .head { top: 0; left: 0; right: 0; display: flex; align-items: flex-start; gap: 8px; padding: 14px 12px 0 18px;
            pointer-events: none; }
    .head .who { flex: 1; min-width: 0; }
    .eyebrow { font-size: 11px; letter-spacing: 0.14em; text-transform: uppercase; opacity: 0.72; }
    .title { margin-top: 2px; font-size: 24px; line-height: 1.15; font-weight: 700; letter-spacing: -0.01em;
             overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .caption { display: flex; align-items: center; gap: 6px; margin-top: 4px; min-height: 18px;
               font-size: 12px; opacity: 0.85; }
    .caption .dot { width: 8px; height: 8px; border-radius: 50%; background: rgb(var(--ds-bad));
                    box-shadow: 0 0 0 0 rgba(var(--ds-bad), 0.6); animation: pulse 2s ease-out infinite; }
    .caption .dot[hidden] { display: none; }
    .glass { display: flex; align-items: center; gap: 2px; padding: 3px; border-radius: 999px; pointer-events: auto;
             background: rgba(10, 11, 15, 0.45); border: 1px solid rgba(255, 255, 255, 0.16);
             backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px); box-shadow: 0 2px 10px rgba(0, 0, 0, 0.35); }
    .glass button { width: 34px; height: 34px; padding: 0; border: 0; border-radius: 50%; cursor: pointer;
                    display: grid; place-items: center; background: transparent; color: #fff; --mdc-icon-size: 20px; }
    .glass button:hover { background: rgba(255, 255, 255, 0.14); }
    .glass button.on { background: rgb(var(--ds-ok)); color: #06281d; }
    .glass button:disabled { opacity: 0.4; cursor: default; }
    .play { inset: 0; display: grid; place-items: center; width: 100%; height: 100%; padding: 0; border: 0;
            background: none; cursor: pointer; color: #fff; }
    .play span { width: 76px; height: 76px; border-radius: 50%; display: grid; place-items: center; --mdc-icon-size: 42px;
                 background: rgba(10, 11, 15, 0.45); border: 1px solid rgba(255, 255, 255, 0.2);
                 backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px);
                 transition: transform 0.14s ease, background 0.2s ease; }
    .play:hover span, .play:focus-visible span { background: rgb(var(--ds-ok)); color: #06281d; transform: scale(1.05); }
    .timer { left: 0; right: 0; bottom: 0; height: 3px; background: rgba(255, 255, 255, 0.14); }
    .timer i { display: block; height: 100%; width: 100%; transform-origin: left; background: rgb(var(--ds-ok)); }
    .timer.run i { animation: drain var(--dur, 90s) linear forwards; }

    /* ---- Filas: una por puerta ---- */
    .rows { display: flex; flex-direction: column; gap: 6px; }
    .row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px 12px; padding: 10px 10px 10px 12px;
           border-radius: var(--ds-r); background: var(--ds-soft); border: 1px solid var(--ds-line);
           color: var(--ds-fg); transition: background 0.2s ease, border-color 0.2s ease; }
    .row.active { background: rgba(var(--ds-ok), 0.08); border-color: rgba(var(--ds-ok), 0.45); }
    .row.off { opacity: 0.55; }
    .lead { width: 40px; height: 40px; flex: none; display: grid; place-items: center; border-radius: 13px; cursor: pointer;
            border: 0; padding: 0; background: var(--ds-soft); color: var(--ds-fg2); --mdc-icon-size: 22px; }
    .row.active .lead { background: rgba(var(--ds-ok), 0.16); color: rgb(var(--ds-ok)); }
    .info { flex: 1 1 0; min-width: 0; cursor: pointer; background: none; border: 0; padding: 0; text-align: left; }
    .rn { font-size: 16px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .rc { margin-top: 2px; font-size: 12px; color: var(--ds-fg2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    /* Mezclados con el texto del tema: el ámbar puro no se lee sobre un fondo claro. */
    .rc.warn { color: color-mix(in srgb, rgb(var(--ds-warn)) 60%, var(--ds-fg)); }
    .rc.bad { color: color-mix(in srgb, rgb(var(--ds-bad)) 70%, var(--ds-fg)); }
    .rc.ok { color: color-mix(in srgb, rgb(var(--ds-ok)) 60%, var(--ds-fg)); }
    .acts { display: flex; align-items: center; gap: 8px; flex: none; }
    .view { width: 44px; height: 44px; flex: none; padding: 0; border-radius: 50%; cursor: pointer; display: grid;
            place-items: center; background: var(--ds-soft); border: 1px solid var(--ds-line); color: var(--ds-fg);
            --mdc-icon-size: 22px; transition: transform 0.12s ease, background 0.2s ease; }
    .view:hover { background: var(--ds-line); }
    .view.on { background: rgb(var(--ds-ok)); border-color: transparent; color: #06281d;
               box-shadow: 0 6px 18px rgba(var(--ds-ok), 0.35); }
    .view:disabled, .go:disabled { opacity: 0.45; cursor: default; }
    .go { min-width: 104px; height: 44px; padding: 0 16px; border-radius: 22px; cursor: pointer; display: inline-flex;
          align-items: center; justify-content: center; gap: 6px; font-size: 14px; font-weight: 600; white-space: nowrap;
          background: var(--ds-soft); border: 1px solid var(--ds-line); color: var(--ds-fg); --mdc-icon-size: 20px;
          transition: transform 0.12s ease, background 0.2s ease; }
    .go:hover:not(:disabled) { background: var(--ds-line); }
    .view:active:not(:disabled), .go:active:not(:disabled) { transform: scale(0.96); }
    .go.armed { background: rgb(var(--ds-warn)); border-color: transparent; color: #1a1200;
                box-shadow: 0 6px 18px rgba(var(--ds-warn), 0.35); }
    .go.done { background: rgb(var(--ds-ok)); border-color: transparent; color: #04271b;
               box-shadow: 0 6px 18px rgba(var(--ds-ok), 0.35); }
    .go.failed { border-color: rgb(var(--ds-bad)); color: rgb(var(--ds-bad)); }
    .empty { padding: 18px 14px; text-align: center; color: var(--ds-fg2); }
    /* Varias cerraduras: los botones van en su propia línea, repartidos. */
    .row.multi .acts { flex: 1 1 100%; }
    .row.multi .go { flex: 1; min-width: 0; padding: 0 10px; }
    .row.multi .view { margin-right: 2px; }
    /* Muy estrecha: «Abrir» queda en el icono, salvo al pedir confirmación. */
    @container (max-width: 340px) {
      .row:not(.multi) .go { min-width: 44px; padding: 0 12px; }
      .row:not(.multi) .go:not(.armed):not(.done) span { display: none; }
      .row.multi .go ha-icon { display: none !important; }
    }
    @keyframes drain { to { transform: scaleX(0); } }
    @keyframes pulse { 70% { box-shadow: 0 0 0 7px rgba(var(--ds-bad), 0); } 100% { box-shadow: 0 0 0 0 rgba(var(--ds-bad), 0); } }
    @media (prefers-reduced-motion: reduce) {
      .caption .dot, .timer.run i { animation: none; }
      .play span, .view, .go, .row { transition: none; }
    }
  `;

  class GolmarAccountCard extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._config = null;
      this._hass = null;
      this._cache = {};
      this._active = null; // la puerta que enseña el vídeo
      this._playing = false;
      this._muted = true;
      this._twoWay = false;
      this._mic = "off";
      this._status = null;
      this._note = "";
      this._stream = null;
      this._stopTimer = null;
      this._armed = null;
      this._armTimer = null;
      this._done = new Map();
      this._busy = new Set();
      this._errors = new Map();
      this._rows = new Map();
      this._order = "";
      this._posterFailed = new Set();
      this._onVisibility = () => {
        if (document.hidden && this._playing) this._stop();
      };
    }

    // ------------------------------------------------------------ Home Assistant
    static getConfigElement() {
      return document.createElement(EDITOR);
    }

    static getStubConfig() {
      return {};
    }

    setConfig(config) {
      if (!config || typeof config !== "object") throw new Error("Configuración no válida");
      if (config.doors !== undefined && !Array.isArray(config.doors)) {
        throw new Error("doors: tiene que ser una lista de cámaras (camera.…)");
      }
      for (const id of config.doors || []) {
        if (typeof id !== "string" || !id.startsWith("camera.")) {
          throw new Error(`doors: «${id}» no es una cámara (camera.…)`);
        }
      }
      this._stop();
      this._config = { confirm: true, max_seconds: 90, ...config };
      this._cache = {};
      this._posterFailed.clear();
      this._build();
      this._update();
    }

    set hass(hass) {
      const before = this._hass;
      this._hass = hass;
      if (!this._config) return;
      if (this._stream) {
        this._stream.hass = hass;
        this._stream.stateObj = hass.states[this._active];
      }
      if (!before || this._changed(before, hass)) this._update();
    }

    getCardSize() {
      return 3 + Math.max(1, this._doors().length);
    }

    getGridOptions() {
      return { columns: 12, rows: "auto", min_columns: 6 };
    }

    connectedCallback() {
      document.addEventListener("visibilitychange", this._onVisibility);
    }

    disconnectedCallback() {
      document.removeEventListener("visibilitychange", this._onVisibility);
      this._stop();
      clearTimeout(this._armTimer);
      for (const timer of this._done.values()) clearTimeout(timer);
      this._done.clear();
    }

    // ------------------------------------------------------------------ estado
    _t(key) {
      const lang = ((this._hass && this._hass.language) || "es").slice(0, 2);
      return (TEXT[lang] || TEXT.en)[key];
    }

    _doors(hass = this._hass) {
      return hass && this._config ? listDoors(hass, this._config, this._cache) : [];
    }

    _changed(before, after) {
      if (before.language !== after.language || before.entities !== after.entities) return true;
      const ids = this._doors(after).flatMap((door) => [door.id, ...door.buttons.map((b) => b.id)]);
      return ids.some((id) => before.states[id] !== after.states[id]);
    }

    /** La puerta activa: la elegida o, si ya no está, la primera. */
    _current(doors) {
      return doors.find((door) => door.id === this._active) || doors[0] || null;
    }

    // ------------------------------------------------------------------- vídeo
    async _play(doorId) {
      if (!this._hass) return;
      if (this._playing) this._stop();
      const camera = this._hass.states[doorId];
      if (!camera) return;
      this._active = doorId;
      this._playing = true;
      this._note = "";
      this._status = { connecting: true };
      this._twoWay = false;
      this._mic = "off";
      this._update();
      if (!(await loadPlayer())) {
        this._playing = false;
        this._note = this._t("no_player");
        this._update();
        this._moreInfo();
        return;
      }
      // Se paró, o se pasó a otra puerta, mientras se cargaba el reproductor.
      if (!this._playing || this._active !== doorId) return;
      const stream = document.createElement("ha-camera-stream");
      stream.hass = this._hass;
      stream.stateObj = camera;
      stream.muted = this._muted;
      stream.controls = false;
      stream.aspectRatio = ASPECT;
      stream.fitMode = "contain";
      stream.addEventListener("camera-stream-status-changed", (event) => {
        this._status = event.detail || {};
        this._update();
      });
      stream.addEventListener("camera-capabilities-changed", (event) => {
        const capabilities = event.detail && event.detail.capabilities;
        this._twoWay = Boolean(capabilities && capabilities.two_way_audio);
        this._update();
      });
      stream.addEventListener("microphone-changed", (event) => {
        this._mic = (event.detail && event.detail.state) || "off";
        this._update();
      });
      this._stream = stream;
      this._els.stream.replaceChildren(stream);
      const seconds = Number(this._config.max_seconds) || 0;
      if (seconds > 0) {
        this._stopTimer = setTimeout(() => this._stop(this._t("ended")), seconds * 1000);
        this._els.timer.style.setProperty("--dur", `${seconds}s`);
        this._els.timer.classList.remove("run");
        void this._els.timer.offsetWidth; // reinicia la animación
        this._els.timer.classList.add("run");
        this._els.timer.hidden = false;
      }
      this._update();
    }

    _stop(note = "") {
      clearTimeout(this._stopTimer);
      this._stopTimer = null;
      const wasPlaying = this._playing;
      this._playing = false;
      this._status = null;
      this._mic = "off";
      this._twoWay = false;
      if (this._stream) {
        // Quitar el reproductor suelta el vídeo, el sonido y el micrófono.
        this._stream.remove();
        this._stream = null;
      }
      if (this._els) {
        this._els.timer.classList.remove("run");
        this._els.timer.hidden = true;
      }
      if (wasPlaying) {
        this._note = note;
        this._posterFailed.clear();
        if (this._els) this._update();
      }
    }

    /** «Ver» de una fila: arranca esa puerta, o para el vídeo si ya es la que se ve. */
    _toggleView(doorId) {
      if (this._playing && this._active === doorId) this._stop();
      else this._play(doorId);
    }

    /** Tocar una fila enseña su última imagen; con vídeo en marcha, pasa el vídeo a esa puerta. */
    _select(doorId) {
      if (this._active === doorId) return;
      if (this._playing) {
        this._play(doorId);
        return;
      }
      this._active = doorId;
      this._note = "";
      this._update();
    }

    _toggleSound() {
      this._muted = !this._muted;
      if (this._stream) this._stream.muted = this._muted;
      this._update();
    }

    async _toggleMic() {
      if (!this._stream || typeof this._stream.toggleMicrophone !== "function") return;
      await this._stream.toggleMicrophone();
    }

    _moreInfo() {
      const doors = this._doors();
      const door = this._current(doors);
      if (!door) return;
      this.dispatchEvent(
        new CustomEvent("hass-more-info", {
          detail: { entityId: door.id },
          bubbles: true,
          composed: true,
        })
      );
    }

    // ----------------------------------------------------------------- apertura
    _pressOpen(entityId) {
      if (this._busy.has(entityId) || this._done.has(entityId)) return;
      if (this._config.confirm && this._armed !== entityId) {
        this._armed = entityId;
        clearTimeout(this._armTimer);
        this._armTimer = setTimeout(() => {
          this._armed = null;
          this._update();
        }, ARM_MS);
        this._update();
        return;
      }
      clearTimeout(this._armTimer);
      this._armed = null;
      this._open(entityId);
    }

    async _open(entityId) {
      this._busy.add(entityId);
      this._errors.delete(entityId);
      this._update();
      try {
        await this._hass.callService("button", "press", { entity_id: entityId });
        this._done.set(
          entityId,
          setTimeout(() => {
            this._done.delete(entityId);
            this._update();
          }, DONE_MS)
        );
      } catch (err) {
        this._errors.set(entityId, (err && err.message) || this._t("open_failed"));
      } finally {
        this._busy.delete(entityId);
        this._update();
      }
    }

    // ------------------------------------------------------------------- pintado
    _build() {
      const root = this.shadowRoot;
      root.innerHTML = `
        <style>${STYLE}</style>
        <ha-card>
          <div class="hero">
            <img class="fill poster" alt="">
            <div class="holder"><ha-icon icon="${ICON.no_video}"></ha-icon><span></span></div>
            <div class="fill stream"></div>
            <div class="shade"></div>
            <button class="play" type="button"><span><ha-icon icon="${ICON.play}"></ha-icon></span></button>
            <div class="head">
              <div class="who">
                <div class="eyebrow"></div>
                <div class="title"></div>
                <div class="caption"><i class="dot"></i><span></span></div>
              </div>
              <div class="glass">
                <button type="button" data-act="sound"><ha-icon></ha-icon></button>
                <button type="button" data-act="talk"><ha-icon></ha-icon></button>
                <button type="button" data-act="expand"><ha-icon icon="${ICON.expand}"></ha-icon></button>
                <button type="button" data-act="stop"><ha-icon icon="${ICON.stop}"></ha-icon></button>
              </div>
            </div>
            <div class="timer" hidden><i></i></div>
          </div>
          <div class="rows"></div>
        </ha-card>`;
      const $ = (selector) => root.querySelector(selector);
      this._els = {
        poster: $(".poster"),
        holder: $(".holder"),
        holderText: $(".holder span"),
        stream: $(".stream"),
        play: $(".play"),
        eyebrow: $(".eyebrow"),
        title: $(".title"),
        dot: $(".caption .dot"),
        caption: $(".caption span"),
        glass: $(".glass"),
        sound: $('[data-act="sound"]'),
        talk: $('[data-act="talk"]'),
        expand: $('[data-act="expand"]'),
        stop: $('[data-act="stop"]'),
        timer: $(".timer"),
        rows: $(".rows"),
      };
      this._rows.clear();
      this._order = "";
      this._els.play.addEventListener("click", () => {
        const door = this._current(this._doors());
        if (door) this._play(door.id);
      });
      this._els.stop.addEventListener("click", () => this._stop());
      this._els.sound.addEventListener("click", () => this._toggleSound());
      this._els.talk.addEventListener("click", () => this._toggleMic());
      this._els.expand.addEventListener("click", () => this._moreInfo());
      this._els.poster.addEventListener("error", () => {
        this._posterFailed.add(this._active);
        this._update();
      });
    }

    _update() {
      const els = this._els;
      if (!els || !this._config) return;
      const hass = this._hass;
      const doors = this._doors();
      const door = this._current(doors);
      const camera = door && hass && hass.states[door.id];
      const playing = this._playing && Boolean(door);

      els.eyebrow.textContent = this._config.name || this._t("eyebrow");
      els.title.textContent = door ? door.title : this._t("no_doors");

      // Imagen: la última que tenga la cámara; nunca abre el vídeo.
      const picture = camera && camera.attributes.entity_picture;
      const showPoster = Boolean(!playing && picture && !this._posterFailed.has(door.id));
      if (showPoster) {
        const url = hass.hassUrl ? hass.hassUrl(picture) : picture;
        if (els.poster.getAttribute("src") !== url) els.poster.setAttribute("src", url);
      }
      els.poster.hidden = !showPoster;
      els.holder.hidden = playing || showPoster;
      els.holderText.textContent = this._t("no_image");
      els.play.hidden = playing || !camera || camera.state === "unavailable";
      els.play.title = door ? `${this._t("view")} ${door.title}` : "";
      els.stream.hidden = !playing;

      // Rótulo bajo el título.
      let caption = "";
      let live = false;
      if (playing && this._status) {
        if (this._status.disconnected || this._status.unavailable) caption = this._t("stream_failed");
        else if (this._status.connecting) caption = this._t("connecting");
        else live = true;
      }
      if (playing && !caption) caption = this._t("live");
      if (!playing) caption = this._note || (showPoster ? this._t("last_image") : "");
      els.caption.textContent = caption;
      els.dot.hidden = !live;

      // Controles del vídeo: solo con el vídeo en marcha.
      els.glass.hidden = !playing;
      const hasAudio = !this._status || this._status.hasAudio !== false;
      els.sound.hidden = !hasAudio;
      els.sound.title = this._muted ? this._t("sound_on") : this._t("sound_off");
      els.sound.querySelector("ha-icon").setAttribute("icon", this._muted ? ICON.sound_on : ICON.sound_off);
      els.sound.classList.toggle("on", !this._muted);
      const micOn = this._mic === "on" || this._mic === "connecting";
      els.talk.hidden = !this._twoWay;
      els.talk.querySelector("ha-icon").setAttribute("icon", micOn ? ICON.talk_off : ICON.talk);
      els.talk.classList.toggle("on", micOn);
      const secure = window.isSecureContext !== false;
      els.talk.disabled = !secure && !micOn;
      els.talk.title = !secure
        ? this._t("talk_https")
        : this._mic === "denied"
          ? this._t("talk_denied")
          : micOn
            ? this._t("talk_off")
            : this._t("talk");
      els.expand.title = this._t("expand");
      els.stop.title = this._t("stop");

      this._updateRows(doors, door);
    }

    _updateRows(doors, current) {
      const els = this._els;
      const hass = this._hass;
      if (!doors.length) {
        this._rows.clear();
        this._order = "";
        els.rows.replaceChildren(
          Object.assign(document.createElement("div"), {
            className: "empty",
            textContent: this._t("no_doors"),
          })
        );
        return;
      }
      const seen = new Set();
      for (const door of doors) {
        seen.add(door.id);
        let row = this._rows.get(door.id);
        if (!row) {
          row = this._makeRow(door);
          this._rows.set(door.id, row);
        }
        this._fillRow(row, door, door.id === (current && current.id), hass);
      }
      for (const id of [...this._rows.keys()]) if (!seen.has(id)) this._rows.delete(id);
      const order = doors.map((door) => door.id).join("|");
      if (order !== this._order) {
        els.rows.replaceChildren(...doors.map((door) => this._rows.get(door.id).el));
        this._order = order;
      }
    }

    _makeRow(door) {
      const el = document.createElement("div");
      el.className = "row";
      el.innerHTML = `
        <button class="lead" type="button" tabindex="-1" aria-hidden="true"><ha-icon></ha-icon></button>
        <button class="info" type="button"><div class="rn"></div><div class="rc"></div></button>
        <div class="acts">
          <button class="view" type="button"><ha-icon></ha-icon></button>
          <span class="opens" style="display: contents"></span>
        </div>`;
      const q = (selector) => el.querySelector(selector);
      const row = {
        el,
        lead: q(".lead"),
        leadIcon: q(".lead ha-icon"),
        name: q(".rn"),
        caption: q(".rc"),
        view: q(".view"),
        viewIcon: q(".view ha-icon"),
        opens: q(".opens"),
        signature: "",
        goes: new Map(),
      };
      const select = () => this._select(door.id);
      row.lead.addEventListener("click", select);
      q(".info").addEventListener("click", select);
      row.view.addEventListener("click", () => this._toggleView(door.id));
      return row;
    }

    _fillRow(row, door, active, hass) {
      const camera = hass && hass.states[door.id];
      const cameraDown = !camera || camera.state === "unavailable";
      const viewing = this._playing && active;
      row.el.classList.toggle("active", active);
      row.el.classList.toggle("off", cameraDown);
      row.el.classList.toggle("multi", door.buttons.length > 1);
      row.name.textContent = door.title;
      row.leadIcon.setAttribute("icon", viewing ? ICON.live : ICON.door);

      // Botón «Ver»: el relleno verde dice qué puerta se está viendo.
      row.view.classList.toggle("on", viewing);
      row.view.disabled = cameraDown;
      row.view.title = viewing ? this._t("stop") : `${this._t("view")} ${door.title}`;
      row.viewIcon.setAttribute("icon", viewing ? ICON.stop : ICON.play);

      // Botones de apertura: se rehacen solo si cambia la lista.
      const signature = door.buttons.map((b) => `${b.id}:${b.tag}`).join("|");
      if (signature !== row.signature) {
        row.signature = signature;
        row.goes.clear();
        const goes = door.buttons.map((lock) => {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "go";
          button.innerHTML = `<ha-icon icon="${ICON.open}"></ha-icon><span></span>`;
          button.addEventListener("click", () => this._pressOpen(lock.id));
          row.goes.set(lock.id, { button, text: button.querySelector("span") });
          return button;
        });
        row.opens.replaceChildren(...goes);
      }
      let caption = "";
      let tone = "";
      for (const lock of door.buttons) {
        const go = row.goes.get(lock.id);
        const state = hass && hass.states[lock.id];
        const label = door.buttons.length > 1 ? `${this._t("open")} ${lock.tag}` : this._t("open");
        let text = label;
        go.button.classList.remove("armed", "done", "failed");
        go.button.disabled = !state || state.state === "unavailable";
        if (this._done.has(lock.id)) {
          go.button.classList.add("done");
          text = this._t("opened");
          caption = this._t("opened");
          tone = "ok";
        } else if (this._busy.has(lock.id)) {
          text = this._t("opening");
          go.button.disabled = true;
          caption = this._t("opening");
        } else if (this._armed === lock.id) {
          go.button.classList.add("armed");
          text = this._t("sure");
          caption = this._t("press_again");
          tone = "warn";
        } else if (this._errors.has(lock.id)) {
          go.button.classList.add("failed");
          caption = `${this._t("open_failed")}: ${this._errors.get(lock.id)}`;
          tone = "bad";
        }
        go.text.textContent = text;
        go.button.title = lock.label;
        go.button.setAttribute("aria-label", `${label} · ${door.title}`);
      }
      if (!caption) {
        if (cameraDown) caption = this._t("unavailable");
        else if (viewing) caption = this._t("live");
        else if (door.buttons.length > 1) caption = `${door.buttons.length} ${this._t("locks")}`;
      }
      row.caption.textContent = caption;
      row.caption.className = `rc ${tone}`.trim();
      row.caption.hidden = !caption;
    }
  }

  // ------------------------------------------------------------------ editor
  class GolmarAccountCardEditor extends HTMLElement {
    setConfig(config) {
      this._config = config;
      this._render();
    }

    set hass(hass) {
      this._hass = hass;
      this._render();
    }

    _render() {
      if (!this._config || !this._hass) return;
      if (!this._form) {
        this._form = document.createElement("ha-form");
        this._form.computeLabel = (schema) => this._labels()[schema.name] || schema.name;
        this._form.addEventListener("value-changed", (event) => {
          const value = { ...event.detail.value };
          for (const key of Object.keys(value)) {
            if (value[key] === "" || (Array.isArray(value[key]) && !value[key].length)) delete value[key];
          }
          this.dispatchEvent(
            new CustomEvent("config-changed", { detail: { config: value }, bubbles: true, composed: true })
          );
        });
        this.append(this._form);
      }
      this._form.hass = this._hass;
      this._form.data = this._config;
      this._form.schema = [
        { name: "name", selector: { text: {} } },
        {
          name: "doors",
          selector: { entity: { multiple: true, filter: { domain: "camera", integration: DOMAIN } } },
        },
        { name: "confirm", selector: { boolean: {} } },
        { name: "max_seconds", selector: { number: { min: 10, max: 600, mode: "box", unit_of_measurement: "s" } } },
      ];
    }

    _labels() {
      const es = ((this._hass && this._hass.language) || "es").startsWith("es");
      return es
        ? {
            name: "Título (opcional)",
            doors: "Puertas (vacío = todas las de la cuenta)",
            confirm: "Pedir una segunda pulsación para abrir",
            max_seconds: "Segundos de vídeo como máximo",
          }
        : {
            name: "Title (optional)",
            doors: "Doors (empty = every door of the account)",
            confirm: "Ask for a second press to open",
            max_seconds: "Maximum seconds of video",
          };
    }
  }

  if (!customElements.get(CARD)) customElements.define(CARD, GolmarAccountCard);
  if (!customElements.get(EDITOR)) customElements.define(EDITOR, GolmarAccountCardEditor);

  window.customCards = window.customCards || [];
  if (!window.customCards.some((card) => card.type === CARD)) {
    window.customCards.push({
      type: CARD,
      name: "Golmar · Cuenta",
      description: "Todas las puertas de la cuenta: el vídeo arriba y, por puerta, «Ver» y los botones de apertura.",
      preview: false,
    });
  }

  // Para los tests de la tarjeta en Node.
  window.__golmarAccountCard = { entityLabel, lockTag, listDoors };
})();
