(async () => {
  await window.KidsTimeReady;
  // Native dialogs keep focus inside overlays and restore it on dismissal.
  if (typeof HTMLDialogElement !== "undefined" && typeof HTMLDialogElement.prototype.showModal === "function") {
    document.documentElement.classList.add("has-native-dialogs");
  }
  const panelOpeners = new WeakMap();
  document.querySelectorAll("[data-panel-open]").forEach((button) => {
    const panel = document.getElementById(button.dataset.panelOpen);
    if (!panel) return;
    button.addEventListener("click", (event) => {
      if (button.tagName === "A") event.preventDefault();
      const parentPanel = button.closest("dialog");
      panelOpeners.set(panel, parentPanel ? panelOpeners.get(parentPanel) || button : button);
      document.querySelectorAll("dialog[open]").forEach((open) => open.close());
      panel.showModal();
      button.setAttribute("aria-expanded", "true");
    });
    panel.addEventListener("close", () => button.setAttribute("aria-expanded", "false"));
  });

  const tabletViewport = matchMedia("(min-width: 640px) and (max-width: 1023px)");
  const desktopCollections = matchMedia("(min-width: 1024px)");
  const collectionPages = (list, nav, selector, matches = () => true, desktopPageSize = 0) => {
    if (!list || !nav) return { refresh() {} };
    let page = 1;
    const refresh = (reset = false) => {
      if (reset) page = 1;
      const all = [...list.querySelectorAll(selector)];
      const eligible = all.filter(matches);
      const pageSize = tabletViewport.matches ? 6 : (desktopCollections.matches ? desktopPageSize : 0);
      const pages = pageSize ? Math.max(1, Math.ceil(eligible.length / pageSize)) : 1;
      page = Math.min(page, pages);
      const visible = new Set(pageSize ? eligible.slice((page - 1) * pageSize, page * pageSize) : eligible);
      all.forEach((item) => { item.hidden = !visible.has(item); });
      nav.hidden = !pageSize || pages < 2;
      nav.replaceChildren();
      if (nav.hidden) return;
      const button = (label, value, step = false) => {
        const node = document.createElement("button"); node.type = "button"; node.textContent = label;
        node.dataset.collectionPage = String(value); node.className = step ? "pagination__step" : "pagination__number";
        node.disabled = value < 1 || value > pages;
        if (!step) node.setAttribute("aria-label", `Страница ${value}`);
        if (!step && value === page) { node.classList.add("is-current"); node.setAttribute("aria-current", "page"); }
        return node;
      };
      nav.append(button("Назад", page - 1, true));
      const start = Math.max(1, Math.min(page - 2, pages - 4));
      const numbers = new Set([1, pages]);
      for (let number = start; number <= Math.min(pages, start + 4); number++) numbers.add(number);
      let previous = 0;
      [...numbers].sort((a, b) => a - b).forEach(number => {
        if (number > previous + 1) {
          const ellipsis = document.createElement("span"); ellipsis.textContent = "…"; ellipsis.setAttribute("aria-hidden", "true"); nav.append(ellipsis);
        }
        nav.append(button(String(number), number)); previous = number;
      });
      nav.append(button("Далее", page + 1, true));
      const count = document.createElement("small"); count.textContent = `Страница ${page} из ${pages}`; nav.append(count);
    };
    nav.addEventListener("click", (event) => {
      const button = event.target.closest("[data-collection-page]");
      if (!button || button.disabled) return;
      page = Number(button.dataset.collectionPage); refresh();
      nav.querySelector('[aria-current="page"]')?.focus({preventScroll: true});
      list.scrollIntoView({block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
    });
    tabletViewport.addEventListener("change", () => refresh());
    desktopCollections.addEventListener("change", () => refresh());
    return { refresh };
  };
  const favoritePages = collectionPages(document.querySelector("[data-device-favorites]"), document.querySelector("[data-favorite-pages]"), ".event-card", (card) => card.dataset.favoriteMatch !== "false", 9);
  document.addEventListener("kidstime:favorite-cards-filtered", () => favoritePages.refresh());
  favoritePages.refresh();
  document.querySelectorAll("dialog").forEach((dialog) => {
    dialog.addEventListener("close", () => {
      if (document.querySelector("dialog[open]")) return;
      const opener = panelOpeners.get(dialog);
      if (opener?.getClientRects().length && !opener.closest("dialog:not([open])")) opener.focus({preventScroll: true});
    });
    dialog.querySelectorAll("[data-panel-close]").forEach((button) => button.addEventListener("click", () => dialog.close()));
    dialog.addEventListener("click", (event) => {
      const rect = dialog.getBoundingClientRect();
      if (event.target === dialog && (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom)) dialog.close();
    });
  });

  document.querySelectorAll("[data-avatar-form]").forEach((form) => {
    const input = form.querySelector("[data-avatar-input]");
    const submit = form.querySelector("[data-avatar-submit]");
    submit.hidden = true;
    input.addEventListener("change", () => {
      if (!input.files.length) return;
      if (input.files[0].size > 5 * 1024 * 1024) {
        window.KidsTimeWalk?.notice("Выберите фото размером до 5 МБ.");
        input.value = "";
        return;
      }
      form.requestSubmit();
    });
    form.addEventListener("submit", () => { form.setAttribute("aria-busy", "true"); });
  });

  document.querySelectorAll("[data-format-choices]").forEach((choices) => {
    const native = choices.closest(".filters-form").querySelector("[data-format-select]");
    native.querySelector("select").disabled = true;
    native.hidden = true;
    choices.hidden = false;
    choices.querySelectorAll("input").forEach((input) => { input.disabled = false; });
  });

  document.querySelectorAll("[data-date-control]").forEach((control) => {
    const input = control.querySelector('input[type="date"]');
    const button = control.querySelector("[data-date-picker]");
    if (!input || !button || typeof input.showPicker !== "function") return;
    control.classList.add("has-date-trigger"); button.hidden = false;
    button.addEventListener("click", () => {
      input.focus();
      try { input.showPicker(); }
      catch (_) { control.classList.remove("has-date-trigger"); button.hidden = true; }
    });
  });

  document.querySelectorAll("[data-time-filter]").forEach((filter) => {
    const lower = filter.querySelector("[data-time-min]");
    const upper = filter.querySelector("[data-time-max]");
    const from = filter.querySelector("[name=time_from]");
    const until = filter.querySelector("[name=time_until]");
    const minutes = (value, fallback) => /^\d{2}:\d{2}$/.test(value) ? Number(value.slice(0,2)) * 60 + Number(value.slice(3)) : fallback;
    const clock = (value) => `${String(Math.floor(value / 60)).padStart(2,"0")}:${String(value % 60).padStart(2,"0")}`;
    if (!lower || !upper || !from || !until) return;
    const marks = [480, 720, 1080, 1320];
    // The Figma ruler places its four clock landmarks at equal distances.
    const position = (value) => {
      const segment = value <= marks[1] ? 0 : value <= marks[2] ? 1 : 2;
      return (segment + (value - marks[segment]) / (marks[segment + 1] - marks[segment])) * 100 / 3;
    };
    const timeAt = (value) => {
      const scaled = Math.max(0, Math.min(100, value)) * 3 / 100;
      const segment = Math.min(2, Math.floor(scaled));
      return Math.round((marks[segment] + (scaled - segment) * (marks[segment + 1] - marks[segment])) / 30) * 30;
    };
    const describe = () => {
      const start = minutes(from.value, 480), end = minutes(until.value, 1320);
      lower.setAttribute("aria-valuetext", clock(start)); upper.setAttribute("aria-valuetext", clock(end));
      lower.title = clock(start); upper.title = clock(end);
      filter.style.setProperty("--time-start", `${position(start)}%`);
      filter.style.setProperty("--time-end", `${position(end)}%`);
      filter.querySelectorAll("[data-time-value]").forEach((label) => {
        const value = Number(label.dataset.timeValue);
        label.style.left = `${position(value)}%`;
        label.classList.toggle("is-active", value >= start && value <= end);
      });
      filter.style.setProperty("--time-lower-layer", start === end && end === 1320 ? "3" : "1");
    };
    const sync = () => {
      const start = minutes(from.value, 480), end = minutes(until.value, 1320);
      const fitsSlider = (value) => value >= 480 && value <= 1320 && value % 30 === 0;
      filter.classList.toggle("has-time-slider", start <= end && fitsSlider(start) && fitsSlider(end));
      if (filter.classList.contains("has-time-slider")) { lower.value = position(start); upper.value = position(end); }
      describe();
    };
    const setTime = (input, value) => {
      const start = minutes(from.value, 480), end = minutes(until.value, 1320);
      from.value = clock(input === lower ? Math.max(480, Math.min(value, end)) : start);
      until.value = clock(input === upper ? Math.min(1320, Math.max(value, start)) : end);
      sync();
    };
    [lower, upper].forEach((input) => {
      input.addEventListener("input", () => setTime(input, timeAt(Number(input.value))));
      input.addEventListener("keydown", (event) => {
        const current = minutes(input === lower ? from.value : until.value, input === lower ? 480 : 1320);
        const values = {ArrowLeft: current - 30, ArrowDown: current - 30, ArrowRight: current + 30, ArrowUp: current + 30,
          PageDown: current - 60, PageUp: current + 60, Home: 480, End: 1320};
        if (Object.hasOwn(values, event.key)) { event.preventDefault(); setTime(input, values[event.key]); }
      });
    });
    const track = filter.querySelector(".time-range");
    track?.addEventListener("pointerdown", (event) => {
      if (!event.isPrimary || event.button !== 0) return;
      event.preventDefault();
      const box = track.getBoundingClientRect();
      const point = (x) => Math.max(0, Math.min(100, (x - box.left - 22) / (box.width - 44) * 100));
      const start = Number(lower.value), end = Number(upper.value), pressed = point(event.clientX);
      let input = start === end && Math.abs(pressed - start) < 1 ? null
        : Math.abs(pressed - start) < Math.abs(pressed - end) ? lower : upper;
      (input || lower).focus({preventScroll: true});
      const drag = (move) => {
        if (!input) {
          if (Math.abs(move.clientX - event.clientX) < 1) return;
          input = move.clientX < event.clientX ? lower : upper;
        }
        input.focus({preventScroll: true});
        setTime(input, timeAt(point(move.clientX)));
      };
      const controller = new AbortController();
      const finish = () => {
        controller.abort();
        if (track.hasPointerCapture(event.pointerId)) track.releasePointerCapture(event.pointerId);
      };
      track.setPointerCapture(event.pointerId);
      track.addEventListener("pointermove", drag, {signal: controller.signal});
      track.addEventListener("pointerup", finish, {signal: controller.signal});
      track.addEventListener("pointercancel", finish, {signal: controller.signal});
      if (input) drag(event);
    });
    from.addEventListener("change", sync); until.addEventListener("change", sync); sync();
  });

  const storageKey = "kidstime:saved-walks:" + (window.KidsTimeWalk.owner || "guest");
  const maximumRoutes = 20;
  const walk = window.KidsTimeWalk;
  const notice = (text) => walk?.notice(text);
  const normalizeIds = walk.normalizeIds;
  const readRoutes = () => {
    try {
      const routes = walk.places.initialWalkData(localStorage, walk.owner, true);
      return walk.owner ? routes : routes.filter(route => !route.origin_id && !route.ids.some(walk.places.personalPointId));
    } catch (_) { return []; }
  };
  const writeRoutes = (routes) => {
    try {
      localStorage.setItem(storageKey, JSON.stringify(routes));
      document.dispatchEvent(new Event("kidstime:saved-walks-changed"));
      return true;
    } catch (_) {
      notice("Не удалось сохранить маршрут. Разрешите сохранение данных в браузере.");
      return false;
    }
  };
  const refreshCounts = () => {
    document.querySelectorAll("[data-saved-walk-count]").forEach((node) => { node.textContent = String(readRoutes().length); });
    const count = window.KidsTimeFavorites?.getCount();
    if (Number.isInteger(count)) document.querySelectorAll("[data-favorite-count]").forEach((node) => { node.textContent = String(count); });
  };
  // Use the live selection for both guests and signed-in users.
  document.addEventListener("kidstime:favorites-changed", (event) => {
    if (event.detail?.count !== undefined) document.querySelectorAll("[data-favorite-count]").forEach((node) => { node.textContent = String(event.detail.count); });
  });

  const root = document.querySelector("[data-walk-root]");
  let activeRouteId = null;
  if (root && walk) {
    const wanted = new URLSearchParams(location.search).get("route");
    const saved = readRoutes().find((route) => route.id === wanted);
    if (saved) { if (walk.restore(saved.ids, saved.origin_id)) activeRouteId = saved.id; }
    else if (wanted) notice("Сохранённый маршрут не найден в этом браузере.");
    const dialog = root.querySelector("[data-route-dialog]");
    const form = root.querySelector("[data-save-walk-form]");
    const nameInput = form.elements.name;
    const error = form.querySelector("[data-save-walk-error]");
    const saveButton = root.querySelector("[data-save-walk]");
    const deleteButton = root.querySelector("[data-delete-walk]");
    const update = () => {
      const route = readRoutes().find((item) => item.id === activeRouteId);
      root.querySelectorAll("[data-walk-title]").forEach((node) => { node.textContent = route?.name || "Маршрут на день"; });
      root.classList.toggle("is-saved", Boolean(route));
      saveButton.disabled = !walk.isComplete();
      deleteButton.hidden = !route;
    };
    const clearError = () => {
      nameInput.removeAttribute("aria-invalid");
      error.hidden = true;
      error.textContent = "";
    };
    const showNameError = () => {
      nameInput.setAttribute("aria-invalid", "true");
      error.textContent = "Укажите название маршрута.";
      error.hidden = false;
      nameInput.focus();
    };
    nameInput.addEventListener("input", clearError);
    nameInput.addEventListener("invalid", (event) => {
      event.preventDefault();
      showNameError();
    });
    saveButton.addEventListener("click", () => {
      nameInput.value = readRoutes().find((route) => route.id === activeRouteId)?.name || "";
      clearError();
      dialog.showModal();
      nameInput.focus();
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const name = nameInput.value.trim();
      if (!name) {
        showNameError();
        return;
      }
      const ids = normalizeIds(walk.getEvents().map((item) => item.id));
      const routes = readRoutes();
      const index = routes.findIndex((route) => route.id === activeRouteId);
      if (!ids.length || !walk.isComplete() || (index < 0 && routes.length >= maximumRoutes)) {
        error.textContent = !ids.length ? "Добавьте доступные места в маршрут." : !walk.isComplete() ? "Проверьте доступность точек и выберите начало маршрута." : `Можно сохранить до ${maximumRoutes} маршрутов. Удалите один из прежних.`;
        error.hidden = false;
        return;
      }
      const id = index >= 0 ? activeRouteId : crypto.randomUUID();
      const record = { id, name: name.slice(0, 80), ids };
      if (walk.getOriginRef()) record.origin_id = walk.getOriginRef();
      const createdAt = index >= 0 ? routes[index].created_at : new Date().toISOString();
      if (createdAt) record.created_at = createdAt;
      if (index >= 0) routes[index] = record; else routes.unshift(record);
      if (!writeRoutes(routes)) {
        error.textContent = "Не удалось записать маршрут в браузере."; error.hidden = false; return;
      }
      activeRouteId = id;
      const url = new URL(location.href); url.searchParams.set("route", id); history.replaceState(null, "", url);
      update(); dialog.close(); notice("Маршрут сохранён");
    });
    deleteButton.addEventListener("click", () => {
      if (!window.confirm("Удалить сохранённый маршрут?")) return;
      if (!writeRoutes(readRoutes().filter((route) => route.id !== activeRouteId))) return;
      activeRouteId = null;
      const url = new URL(location.href); url.searchParams.delete("route"); history.replaceState(null, "", url);
      update(); notice("Сохранённый маршрут удалён");
    });
    document.addEventListener("kidstime:walk-loaded", update);
    document.addEventListener("kidstime:walk-loading", update);
    document.addEventListener("kidstime:walk-origin-changed", update);
    document.addEventListener("kidstime:walk-load-error", update);
    document.addEventListener("kidstime:saved-walks-changed", update);
    update();
  }

  const savedRoot = document.querySelector("[data-saved-walks]");
  const savedPages = collectionPages(savedRoot?.querySelector("[data-saved-walks-list]"), savedRoot?.querySelector("[data-saved-walk-pages]"), ".saved-route");
  let sequence = 0;
  const renderRoutes = async () => {
    if (!savedRoot) return;
    const current = ++sequence;
    const list = savedRoot.querySelector("[data-saved-walks-list]");
    list.replaceChildren();
    const routes = readRoutes();
    savedRoot.classList.toggle("is-empty", routes.length === 0);
    if (!routes.length) { list.append(savedRoot.querySelector("[data-saved-walks-empty]").content.cloneNode(true)); savedPages.refresh(); return; }
    for (const route of routes) {
      const card = document.createElement("article"); card.className = "saved-route";
      const link = document.createElement("a"); link.href = `${savedRoot.dataset.walkUrl}?route=${encodeURIComponent(route.id)}`;
      const cover = document.createElement("div"); cover.className = "saved-route__cover";
      const badge = document.createElement("span"); badge.className = "saved-route__badge";
      const totalPoints = route.ids.length + Number(Boolean(route.origin_id));
      const number = document.createElement("span"); number.className = "saved-route__number"; number.textContent = String(totalPoints); number.setAttribute("aria-hidden", "true");
      const count = document.createElement("span"); count.className = "sr-only"; count.textContent = `Точек в маршруте: ${totalPoints}`;
      badge.append(number, count);
      const body = document.createElement("div"); body.className = "saved-route__body";
      const heading = document.createElement("h2"); heading.textContent = route.name; heading.title = route.name;
      const meta = document.createElement("p"); meta.className = "saved-route__meta";
      const fact = (name, label) => {
        const node = document.createElement("span"); node.className = `saved-route__fact saved-route__fact--${name}`;
        const icon = document.createElement("span"); icon.className = `ui-icon ui-icon--${name === "date" ? "calendar" : "child"}`; icon.setAttribute("aria-hidden", "true");
        const value = document.createElement("span"); value.className = "saved-route__value"; value.textContent = "Уточняется";
        node.setAttribute("aria-label", `${label}: уточняется`); node.append(icon, value); meta.append(node);
        return (text, description = text) => { value.textContent = text; node.title = description; node.setAttribute("aria-label", `${label}: ${description}`); };
      };
      const setDate = fact("date", "Даты событий");
      const setAge = fact("age", "Возрастное ограничение");
      const availability = document.createElement("p"); availability.className = "saved-route__availability"; availability.hidden = true;
      body.append(heading, meta, availability); link.append(cover, badge, body);
      const remove = document.createElement("button"); remove.className = "saved-route__remove"; remove.type = "button"; remove.textContent = "Удалить";
      remove.hidden = true; remove.id = `remove-route-${route.id}`; remove.setAttribute("aria-label", `Удалить маршрут «${route.name}»`);
      remove.addEventListener("click", () => { if (window.confirm(`Удалить маршрут «${route.name}»?`)) writeRoutes(readRoutes().filter((item) => item.id !== route.id)); });
      const actions = document.createElement("button"); actions.className = "saved-route__actions"; actions.type = "button"; actions.textContent = "⋯";
      actions.setAttribute("aria-label", `Действия с маршрутом «${route.name}»`); actions.setAttribute("aria-expanded", "false"); actions.setAttribute("aria-controls", remove.id);
      const reveal = (open) => { card.classList.toggle("is-revealed", open); actions.setAttribute("aria-expanded", String(open)); remove.hidden = !open; };
      actions.addEventListener("click", () => reveal(!card.classList.contains("is-revealed")));
      card.addEventListener("keydown", (event) => { if (event.key === "Escape") { reveal(false); actions.focus(); } });
      let touch = null;
      let suppressClick = false;
      card.addEventListener("pointerdown", (event) => {
        if (event.pointerType !== "mouse" && matchMedia("(max-width: 639px)").matches) touch = { x: event.clientX, y: event.clientY };
      });
      card.addEventListener("pointercancel", () => { touch = null; });
      card.addEventListener("pointerup", (event) => {
        if (!touch) return;
        const dx = event.clientX - touch.x; const dy = event.clientY - touch.y; touch = null;
        if (Math.abs(dx) > 45 && Math.abs(dx) > Math.abs(dy) * 1.5) {
          reveal(dx < 0); suppressClick = true;
          setTimeout(() => { suppressClick = false; }, 500);
        }
      });
      link.addEventListener("click", (event) => { if (suppressClick) { event.preventDefault(); suppressClick = false; } });
      card.append(link, actions, remove); list.append(card);
      walk.resolvePoints(route.ids, savedRoot.dataset.endpoint).then((events) => {
        if (current !== sequence) return;
        const origin = route.origin_id ? walk.places.resolvePersonalOrigin(route.origin_id, walk.getPersonalPoints()) : null;
        const available = events.length + Number(Boolean(origin));
        const complete = available === totalPoints;
        const catalog = events.filter(item => item.kind !== "personal");
        meta.hidden = !catalog.length;
        const dates = [...new Set(catalog.map((item) => typeof item.date === "string" && item.date.trim() ? item.date.trim() : "Уточняется"))];
        if (!complete && !dates.includes("Уточняется")) dates.push("Уточняется");
        setDate(dates.join(" · ") || "Уточняется");
        const ages = catalog.map((item) => typeof item.age === "string" && /^\d+\+$/.test(item.age) ? Number.parseInt(item.age, 10) : null);
        setAge(complete && ages.length && ages.every((age) => age !== null) ? `${Math.max(...ages)}+` : "Уточняется");
        if (!complete) {
          availability.textContent = `Доступно ${available} из ${totalPoints} точек`;
          availability.hidden = false;
        }
        const photo = events.find((item) => item.cover)?.cover;
        if (photo) { const image = document.createElement("img"); image.src = photo; image.alt = ""; image.loading = "lazy"; image.referrerPolicy = "no-referrer"; cover.append(image); }
      }).catch(() => {
        if (current !== sequence) return;
        availability.textContent = "Не удалось проверить точки. Откройте маршрут ещё раз.";
        availability.hidden = false;
      });
    }
    savedPages.refresh();
  };
  document.addEventListener("kidstime:saved-walks-changed", () => { refreshCounts(); renderRoutes(); });
  document.addEventListener("kidstime:personal-points-changed", renderRoutes);
  window.addEventListener("storage", (event) => {
    if (event.key === storageKey || event.key === null) document.dispatchEvent(new Event("kidstime:saved-walks-changed"));
    if (event.key === "kidstime:favorites") refreshCounts();
  });
  refreshCounts(); renderRoutes();
})();
