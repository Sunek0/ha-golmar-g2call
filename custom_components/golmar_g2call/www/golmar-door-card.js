/*
 * Golmar G2Call+ · tarjeta de puerta (golmar-door-card)
 *
 * Una tarjeta = una puerta: su cámara y los botones que la abren. No pide vídeo
 * hasta que se pulsa «Ver»: antes solo enseña la última imagen que ya tuviera la
 * cámara (que no abre el monitor), y al parar o al pasar 90 s se suelta el vídeo.
 *
 * El reproductor es el `ha-camera-stream` del propio Home Assistant, el mismo que
 * usa su ventana de detalle: trae WebRTC, el sonido y el micrófono (hablar).
 *
 *   type: custom:golmar-door-card
 *   camera: camera.golmar_g2call_portal      # obligatorio
 *   name: Portal                             # opcional
 *   buttons: [button.golmar_g2call_portal]   # opcional: por defecto, los de la cámara
 *   confirm: true                            # pedir una segunda pulsación para abrir
 *   max_seconds: 90                          # el monitor corta el vídeo a los 90 s
 */
(() => {
  const CARD = "golmar-door-card";
  const EDITOR = "golmar-door-card-editor";
  const ASPECT = 352 / 288; // la imagen del monitor
  const ARM_MS = 4000; // tiempo para confirmar una apertura
  const DONE_MS = 3000; // cuánto se queda el «Abierta»
  const LOAD_MS = 8000; // espera al reproductor de Home Assistant

  const TEXT = {
    es: {
      play: "Ver",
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
      no_image: "Sin imagen todavía",
      open: "Abrir",
      confirm: "¿Abrir? Pulsa otra vez",
      opening: "Abriendo…",
      opened: "Abierta",
      no_player: "No se pudo cargar el reproductor: se abre en grande",
      stream_failed: "No hay vídeo ahora mismo",
      no_camera: "No encuentro la cámara",
      no_doors: "Esta puerta no tiene botones de apertura",
      open_failed: "No se pudo abrir",
    },
    en: {
      play: "View",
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
      no_image: "No picture yet",
      open: "Open",
      confirm: "Open? Press again",
      opening: "Opening…",
      opened: "Opened",
      no_player: "Could not load the player: opening it larger",
      stream_failed: "No video right now",
      no_camera: "Camera not found",
      no_doors: "This door has no opening buttons",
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
    open: "mdi:door-open",
  };

  /** El nombre de un botón sin el del dispositivo ("Golmar G2Call+ Portal" -> "Portal"). */
  function buttonLabel(hass, entityId) {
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

  /** Los botones de apertura: los de la configuración o, si no hay, los de la cámara. */
  function doorButtons(config, camera) {
    if (Array.isArray(config.buttons) && config.buttons.length) {
      return config.buttons;
    }
    const found = camera && camera.attributes && camera.attributes.open_buttons;
    return Array.isArray(found) ? found : [];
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

  class GolmarDoorCard extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._config = null;
      this._hass = null;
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
      this._posterFailed = false;
      this._onVisibility = () => {
        if (document.hidden && this._playing) this._stop();
      };
    }

    // ------------------------------------------------------------ Home Assistant
    static getConfigElement() {
      return document.createElement(EDITOR);
    }

    static getStubConfig(hass) {
      const camera = Object.keys(hass.states).find(
        (id) => id.startsWith("camera.") && hass.states[id].attributes.open_buttons !== undefined
      );
      return { camera: camera || "" };
    }

    setConfig(config) {
      if (!config || typeof config.camera !== "string" || !config.camera.startsWith("camera.")) {
        throw new Error("camera: hace falta la entidad de la cámara (camera.…)");
      }
      this._stop();
      this._config = { confirm: true, max_seconds: 90, ...config };
      this._posterFailed = false;
      this._build();
      this._update();
    }

    set hass(hass) {
      const before = this._hass;
      this._hass = hass;
      if (!this._config) return;
      if (this._stream) {
        this._stream.hass = hass;
        this._stream.stateObj = hass.states[this._config.camera];
      }
      if (!before || this._changed(before, hass)) this._update();
    }

    getCardSize() {
      return 5;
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

    _changed(before, after) {
      const ids = [this._config.camera, ...this._buttons()];
      return ids.some((id) => before.states[id] !== after.states[id]) || before.language !== after.language;
    }

    _buttons() {
      const camera = this._hass && this._hass.states[this._config.camera];
      return doorButtons(this._config, camera);
    }

    // ------------------------------------------------------------------- vídeo
    async _play() {
      if (this._playing || !this._hass) return;
      const camera = this._hass.states[this._config.camera];
      if (!camera) return;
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
      if (!this._playing) return; // se paró mientras se cargaba el reproductor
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
      if (wasPlaying) {
        this._note = note;
        this._posterFailed = false;
        if (this._els) this._update();
      }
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
      this.dispatchEvent(
        new CustomEvent("hass-more-info", {
          detail: { entityId: this._config.camera },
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
        <style>
          ha-card { overflow: hidden; }
          .head { display: flex; align-items: center; gap: 8px; padding: 12px 16px 8px; }
          .name { font-size: 1.1em; font-weight: 500; flex: 1; min-width: 0;
                  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
          .note { color: var(--secondary-text-color); font-size: 0.9em; }
          .view { position: relative; background: #000; aspect-ratio: ${ASPECT}; }
          .view > * { position: absolute; inset: 0; width: 100%; height: 100%; }
          .view img { object-fit: contain; }
          .stream ha-camera-stream { display: block; width: 100%; height: 100%; }
          .holder { display: flex; flex-direction: column; align-items: center; justify-content: center;
                    gap: 8px; color: #fff; opacity: 0.8; text-align: center; padding: 16px; box-sizing: border-box; }
          .play { display: flex; align-items: center; justify-content: center; background: none; border: 0;
                  cursor: pointer; color: #fff; }
          .play span { width: 72px; height: 72px; border-radius: 50%; display: flex; align-items: center;
                       justify-content: center; background: rgba(0, 0, 0, 0.55);
                       --mdc-icon-size: 44px; }
          .play:hover span, .play:focus-visible span { background: var(--primary-color); }
          .bar { top: auto; height: auto; display: flex; gap: 8px; padding: 8px; justify-content: flex-end;
                 background: linear-gradient(transparent, rgba(0, 0, 0, 0.6)); }
          .bar button { width: 40px; height: 40px; border-radius: 50%; border: 0; cursor: pointer;
                        display: flex; align-items: center; justify-content: center;
                        background: rgba(0, 0, 0, 0.55); color: #fff; }
          .bar button.on { background: var(--primary-color); }
          .bar button:disabled { opacity: 0.4; cursor: default; }
          .bar .grow { flex: 1; }
          .status { top: 8px; left: 8px; right: auto; bottom: auto; width: auto; height: auto;
                    padding: 2px 10px; border-radius: 12px; background: rgba(0, 0, 0, 0.6);
                    color: #fff; font-size: 0.85em; }
          .doors { display: flex; flex-wrap: wrap; gap: 8px; padding: 12px 16px; }
          .doors button { flex: 1 1 140px; min-height: 44px; display: flex; align-items: center;
                          justify-content: center; gap: 8px; padding: 0 12px; cursor: pointer;
                          border-radius: var(--ha-card-border-radius, 12px);
                          border: 1px solid var(--divider-color); font: inherit;
                          background: var(--secondary-background-color); color: var(--primary-text-color); }
          .doors button.armed { background: var(--warning-color, #ff9800); color: #000; border-color: transparent; }
          .doors button.done { background: var(--success-color, #43a047); color: #fff; border-color: transparent; }
          .doors button:disabled { opacity: 0.5; cursor: default; }
          .error { color: var(--error-color); padding: 0 16px 12px; font-size: 0.9em; }
          .empty { padding: 12px 16px; color: var(--secondary-text-color); }
          [hidden] { display: none !important; }
        </style>
        <ha-card>
          <div class="head"><span class="name"></span><span class="note"></span></div>
          <div class="view">
            <img class="poster" alt="">
            <div class="holder"><ha-icon icon="mdi:video-off-outline"></ha-icon><span></span></div>
            <button class="play" type="button"><span><ha-icon icon="${ICON.play}"></ha-icon></span></button>
            <div class="stream"></div>
            <div class="status"></div>
            <div class="bar">
              <button type="button" data-act="sound"><ha-icon></ha-icon></button>
              <button type="button" data-act="talk"><ha-icon></ha-icon></button>
              <button type="button" data-act="expand"><ha-icon icon="${ICON.expand}"></ha-icon></button>
              <span class="grow"></span>
              <button type="button" data-act="stop"><ha-icon icon="${ICON.stop}"></ha-icon></button>
            </div>
          </div>
          <div class="doors"></div>
          <div class="error"></div>
        </ha-card>`;
      const $ = (selector) => root.querySelector(selector);
      this._els = {
        name: $(".name"),
        note: $(".note"),
        poster: $(".poster"),
        holder: $(".holder"),
        holderText: $(".holder span"),
        play: $(".play"),
        stream: $(".stream"),
        status: $(".status"),
        bar: $(".bar"),
        sound: $('[data-act="sound"]'),
        talk: $('[data-act="talk"]'),
        expand: $('[data-act="expand"]'),
        stop: $('[data-act="stop"]'),
        doors: $(".doors"),
        error: $(".error"),
      };
      this._els.play.addEventListener("click", () => this._play());
      this._els.stop.addEventListener("click", () => this._stop());
      this._els.sound.addEventListener("click", () => this._toggleSound());
      this._els.talk.addEventListener("click", () => this._toggleMic());
      this._els.expand.addEventListener("click", () => this._moreInfo());
      this._els.poster.addEventListener("error", () => {
        this._posterFailed = true;
        this._update();
      });
    }

    _update() {
      const els = this._els;
      if (!els || !this._config) return;
      const hass = this._hass;
      const camera = hass && hass.states[this._config.camera];
      const playing = this._playing;
      els.name.textContent =
        this._config.name || (camera && camera.attributes.friendly_name) || this._config.camera;
      els.note.textContent = playing ? "" : this._note;

      // Imagen: la última que tenga la cámara; nunca abre el vídeo.
      const picture = camera && camera.attributes.entity_picture;
      const showPoster = !playing && picture && !this._posterFailed;
      if (showPoster) {
        const url = hass.hassUrl ? hass.hassUrl(picture) : picture;
        if (els.poster.getAttribute("src") !== url) els.poster.setAttribute("src", url);
      }
      els.poster.hidden = !showPoster;
      els.holder.hidden = playing || showPoster;
      els.holderText.textContent = camera ? this._t("no_image") : this._t("no_camera");
      els.play.hidden = playing || !camera;
      els.play.title = this._t("play");
      els.stream.hidden = !playing;

      // Controles del vídeo.
      els.bar.hidden = !playing;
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

      // Estado del vídeo.
      let status = "";
      if (playing && this._status) {
        if (this._status.disconnected || this._status.unavailable) status = this._t("stream_failed");
        else if (this._status.connecting) status = this._t("connecting");
      }
      els.status.textContent = status;
      els.status.hidden = !status;

      this._updateDoors();
    }

    _updateDoors() {
      const els = this._els;
      const hass = this._hass;
      const ids = hass ? this._buttons() : [];
      if (!ids.length) {
        els.doors.replaceChildren(
          Object.assign(document.createElement("div"), {
            className: "empty",
            textContent: this._t("no_doors"),
          })
        );
        els.error.textContent = "";
        return;
      }
      const buttons = ids.map((id) => {
        const state = hass.states[id];
        const button = document.createElement("button");
        button.type = "button";
        const icon = document.createElement("ha-icon");
        icon.setAttribute("icon", ICON.open);
        const label = document.createElement("span");
        let text = `${this._t("open")} ${buttonLabel(hass, id)}`;
        if (this._done.has(id)) {
          button.classList.add("done");
          text = this._t("opened");
        } else if (this._busy.has(id)) {
          text = this._t("opening");
          button.disabled = true;
        } else if (this._armed === id) {
          button.classList.add("armed");
          text = this._t("confirm");
        }
        if (!state || state.state === "unavailable") button.disabled = true;
        label.textContent = text;
        button.append(icon, label);
        button.addEventListener("click", () => this._pressOpen(id));
        return button;
      });
      els.doors.replaceChildren(...buttons);
      const failed = ids.find((id) => this._errors.has(id));
      els.error.textContent = failed ? `${this._t("open_failed")}: ${this._errors.get(failed)}` : "";
    }
  }

  // ------------------------------------------------------------------ editor
  class GolmarDoorCardEditor extends HTMLElement {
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
            const empty = value[key] === "" || (Array.isArray(value[key]) && !value[key].length);
            if (empty && key !== "camera") delete value[key];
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
        {
          name: "camera",
          required: true,
          selector: { entity: { filter: { domain: "camera", integration: "golmar_g2call" } } },
        },
        { name: "name", selector: { text: {} } },
        {
          name: "buttons",
          selector: { entity: { multiple: true, filter: { domain: "button", integration: "golmar_g2call" } } },
        },
        { name: "confirm", selector: { boolean: {} } },
        { name: "max_seconds", selector: { number: { min: 10, max: 600, mode: "box", unit_of_measurement: "s" } } },
      ];
    }

    _labels() {
      const es = ((this._hass && this._hass.language) || "es").startsWith("es");
      return es
        ? {
            camera: "Cámara de la puerta",
            name: "Nombre (opcional)",
            buttons: "Botones de apertura (vacío = los de la cámara)",
            confirm: "Pedir una segunda pulsación para abrir",
            max_seconds: "Segundos de vídeo como máximo",
          }
        : {
            camera: "Door camera",
            name: "Name (optional)",
            buttons: "Opening buttons (empty = the camera's own)",
            confirm: "Ask for a second press to open",
            max_seconds: "Maximum seconds of video",
          };
    }
  }

  if (!customElements.get(CARD)) customElements.define(CARD, GolmarDoorCard);
  if (!customElements.get(EDITOR)) customElements.define(EDITOR, GolmarDoorCardEditor);

  window.customCards = window.customCards || [];
  if (!window.customCards.some((card) => card.type === CARD)) {
    window.customCards.push({
      type: CARD,
      name: "Golmar · Puerta",
      description: "Una puerta del porterillo: vídeo a demanda, sonido, hablar y botones de apertura.",
      preview: false,
    });
  }

  // Para los tests de la tarjeta en Node.
  window.__golmarDoorCard = { buttonLabel, doorButtons };
})();
