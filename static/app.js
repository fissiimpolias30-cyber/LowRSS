(function () {
  "use strict";

  const refreshButton = document.getElementById("refresh-btn");
  const statusLine = document.getElementById("refresh-status");
  const lastResultLine = document.getElementById("last-result");
  const feed = document.getElementById("feed");
  const netstatLine = document.getElementById("netstat");
  const themeToggle = document.getElementById("theme-toggle");
  const THEME_STORAGE_KEY = "lowrss-theme";
  const FONT_SIZE_STORAGE_KEY = "lowrss-font-size";
  const FONT_SIZES = [14, 16, 18, 20];
  const FEED_SCROLL_KEY = "lowrss-feed-scroll";
  const HELP_MODAL_HTML =
    '<div class="help-modal" role="dialog" aria-modal="true" aria-labelledby="help-modal-title">' +
    '  <div class="help-modal-head">' +
    '    <h2 id="help-modal-title">Клавиатурные сокращения</h2>' +
    '    <button type="button" class="help-modal-close secondary-button" aria-label="Закрыть подсказку">Закрыть ✕</button>' +
    "  </div>" +
    '  <div class="help-modal-body">' +
    "    <p><strong>Лента:</strong> <kbd>j</kbd>/<kbd>k</kbd> — следующая/предыдущая карточка, " +
    "<kbd>o</kbd> или <kbd>Enter</kbd> — открыть выбранную, <kbd>r</kbd> — обновить ленту, " +
    "<kbd>?</kbd> — подсказка.</p>" +
    "    <p><strong>Статья:</strong> <kbd>j</kbd>/<kbd>k</kbd> — следующий/предыдущий абзац или секция, " +
    "<kbd>r</kbd> — обновить статью, <kbd>c</kbd> — к комментариям, <kbd>?</kbd> — подсказка.</p>" +
    '    <p class="help-modal-note">Сокращения не срабатывают в полях ввода. <kbd>Esc</kbd> закрывает подсказку.</p>' +
    '    <p><a class="back-link" href="/help">Полная справка →</a></p>' +
    "  </div>" +
    "</div>";
  let currentFontSize = 16;

  let wasRunning = false;
  let pollTimer = null;
  let showReadingTime = false;
  let autoRefreshSeconds = 0;
  let autoRefreshTimer = null;
  let renderedSignature = null;
  let selectedCardIndex = -1;
  let articleSectionIndex = -1;
  let helpModal = null;
  let helpModalLastFocus = null;

  function currentTheme() {
    return document.documentElement.getAttribute("data-theme") === "dark"
      ? "dark"
      : "light";
  }

  function updateThemeButton() {
    if (!themeToggle) {
      return;
    }
    const dark = currentTheme() === "dark";
    themeToggle.textContent = dark ? "☀️" : "🌙";
    const label = dark ? "Включить светлую тему" : "Включить тёмную тему";
    themeToggle.setAttribute("aria-label", label);
    themeToggle.setAttribute("title", label);
  }

  function setupThemeToggle() {
    if (!themeToggle) {
      return;
    }
    updateThemeButton();
    themeToggle.addEventListener("click", function () {
      const next = currentTheme() === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      try {
        window.localStorage.setItem(THEME_STORAGE_KEY, next);
      } catch (error) {
        // localStorage может быть недоступен — тема всё равно переключится.
      }
      updateThemeButton();
    });
  }

  function readFontSize() {
    try {
      const saved = parseInt(
        window.localStorage.getItem(FONT_SIZE_STORAGE_KEY),
        10
      );
      if (FONT_SIZES.indexOf(saved) !== -1) {
        return saved;
      }
    } catch (error) {
      // localStorage может быть недоступен — используем размер по умолчанию.
    }
    const cssSize = parseFloat(
      window.getComputedStyle(document.documentElement).getPropertyValue(
        "--base-font-size"
      )
    );
    if (FONT_SIZES.indexOf(cssSize) !== -1) {
      return cssSize;
    }
    return 16;
  }

  function applyFontSize(size) {
    currentFontSize = size;
    document.documentElement.style.setProperty(
      "--base-font-size",
      size + "px"
    );
    document.querySelectorAll("[data-font-size-label]").forEach(function (el) {
      el.textContent = String(size);
    });
    document.querySelectorAll("[data-font-step]").forEach(function (button) {
      const step = Number(button.dataset.fontStep);
      const atLimit =
        (step < 0 && size <= FONT_SIZES[0]) ||
        (step > 0 && size >= FONT_SIZES[FONT_SIZES.length - 1]);
      button.disabled = atLimit;
    });
  }

  function setupFontSizeControl() {
    applyFontSize(readFontSize());
    document.querySelectorAll("[data-font-step]").forEach(function (button) {
      button.addEventListener("click", function () {
        const step = Number(button.dataset.fontStep);
        if (!step) {
          return;
        }
        const currentIndex = FONT_SIZES.indexOf(currentFontSize);
        const baseIndex = currentIndex === -1 ? 1 : currentIndex;
        const nextIndex = Math.min(
          FONT_SIZES.length - 1,
          Math.max(0, baseIndex + step)
        );
        const next = FONT_SIZES[nextIndex];
        applyFontSize(next);
        try {
          window.localStorage.setItem(FONT_SIZE_STORAGE_KEY, String(next));
        } catch (error) {
          // localStorage может быть недоступен — размер всё равно применится.
        }
      });
    });
  }

  function formatKiB(value) {
    if (typeof value !== "number" || !isFinite(value) || value < 0) {
      return null;
    }
    return value.toFixed(1);
  }

  async function pollNetstat() {
    if (!netstatLine) {
      return;
    }
    try {
      const data = await getJson("/api/netstat");
      const rx = formatKiB(data && data.rx_kib_s);
      const tx = formatKiB(data && data.tx_kib_s);
      if (rx === null || tx === null) {
        throw new Error("некорректный ответ /api/netstat");
      }
      netstatLine.textContent = "Сеть: ↓ " + rx + " КБ/с ↑ " + tx + " КБ/с";
    } catch (error) {
      netstatLine.textContent = "Сеть: N/A";
    }
  }

  function lastResultText(result) {
    if (!result) {
      return "Последний запуск: ещё не выполнялся в этом сеансе.";
    }
    if (typeof result.new !== "number") {
      return "Последний запуск: ошибка — " + (result.error || "неизвестная ошибка");
    }

    let text =
      "Последний запуск: новых " +
      result.new +
      ", обновлено " +
      (result.updated || 0) +
      ", пропущено " +
      (result.skipped || 0);

    const failures = Array.isArray(result.failures) ? result.failures : [];
    if (failures.length > 0) {
      text +=
        "; упали: " +
        failures
          .map(function (item) {
            return (
              (item.source || "?") +
              " (" +
              (item.stage || "?") +
              ": " +
              (item.error || "?") +
              ")"
            );
          })
          .join("; ");
    } else {
      text += "; источники: без ошибок";
    }

    const fallbacks = Array.isArray(result.fallbacks) ? result.fallbacks : [];
    if (fallbacks.length > 0) {
      text +=
        "; robots.txt из старого кэша: " +
        fallbacks
          .map(function (item) {
            return (item.source || "?") + ": " + (item.error || "?");
          })
          .join("; ");
    }

    if (typeof result.avg_speed_kib_s === "number") {
      text += "; средняя скорость: " + result.avg_speed_kib_s.toFixed(1) + " КБ/с";
    }

    return text + ".";
  }

  function statusText(status) {
    if (status.running) {
      return "Статус: идёт загрузка…";
    }
    const last = status.last_result;
    if (!last) {
      return "Статус: ожидание";
    }
    return last.ok ? "Статус: готово" : "Статус: завершено с ошибками";
  }

  function renderStatus(status) {
    if (!statusLine || !refreshButton) {
      return;
    }
    statusLine.textContent = statusText(status);
    if (lastResultLine) {
      lastResultLine.textContent = lastResultText(status.last_result);
    }
    const running = Boolean(status.running);
    refreshButton.disabled = running;
    refreshButton.setAttribute("aria-busy", running ? "true" : "false");
  }

  function makeElement(tag, className, text) {
    const element = document.createElement(tag);
    if (className) {
      element.className = className;
    }
    if (text !== undefined) {
      element.textContent = text;
    }
    return element;
  }

  function safeHttpUrl(value) {
    try {
      const parsed = new URL(String(value || ""), window.location.origin);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        return parsed.href;
      }
    } catch (error) {
      // Некорректный URL заменим на заглушку.
    }
    return "#";
  }

  function createArticleCard(article) {
    const isRead = Boolean(article.is_read);
    const card = makeElement(
      "article",
      isRead ? "news-card" : "news-card is-unread"
    );
    card.dataset.articleId = String(article.id);

    const main = makeElement("div", "news-main");
    const meta = makeElement("div", "news-meta");
    const time = makeElement("time", "", article.display_date || "дата неизвестна");
    if (article.published_at) {
      time.dateTime = article.published_at;
    }
    const source = makeElement("span", "source", article.source || "");
    meta.appendChild(time);
    meta.appendChild(source);
    if (
      showReadingTime &&
      article.reading_time_min !== null &&
      article.reading_time_min !== undefined &&
      Number(article.text_length || 0) > 0
    ) {
      meta.appendChild(
        makeElement(
          "span",
          "reading-meta",
          "≈ " +
            Number(article.reading_time_min) +
            " мин · " +
            Number(article.text_length) +
            " симв."
        )
      );
    }
    if (!isRead) {
      meta.appendChild(makeElement("span", "badge-new", "Новое"));
    }

    const titleRow = makeElement("div", "news-title-row");
    const title = makeElement("h2", "news-title");
    const link = makeElement("a", "", article.title || article.url || "Без заголовка");
    link.href = "/article/" + encodeURIComponent(String(article.id));
    title.appendChild(link);

    const original = makeElement("a", "original-link", "Оригинал ↗");
    original.href = safeHttpUrl(article.url);
    original.target = "_blank";
    original.rel = "noopener noreferrer";

    const exportLinks = makeElement("span", "export-links");
    exportLinks.appendChild(document.createTextNode("Экспорт ("));
    const exportBase =
      "/api/article/" + encodeURIComponent(String(article.id)) + "/export";
    const jsonLink = makeElement("a", "export-link", "JSON");
    jsonLink.href = exportBase + "?format=json";
    jsonLink.target = "_blank";
    jsonLink.rel = "noopener noreferrer";
    const markdownLink = makeElement("a", "export-link", "Markdown");
    markdownLink.href = exportBase + "?format=markdown";
    markdownLink.target = "_blank";
    markdownLink.rel = "noopener noreferrer";
    exportLinks.appendChild(jsonLink);
    exportLinks.appendChild(document.createTextNode(" / "));
    exportLinks.appendChild(markdownLink);
    exportLinks.appendChild(document.createTextNode(")"));

    titleRow.appendChild(title);
    titleRow.appendChild(original);
    titleRow.appendChild(exportLinks);

    main.appendChild(meta);
    main.appendChild(titleRow);

    if (
      article.duplicate_of_id !== null &&
      article.duplicate_of_id !== undefined
    ) {
      const duplicateId = String(article.duplicate_of_id);
      const duplicateNote = makeElement("p", "duplicate-note");
      duplicateNote.appendChild(document.createTextNode("Похоже на "));
      const duplicateLink = makeElement("a", "", "#" + duplicateId);
      duplicateLink.href =
        "/article/" + encodeURIComponent(duplicateId);
      duplicateNote.appendChild(duplicateLink);
      duplicateNote.appendChild(
        document.createTextNode(
          " (" + (article.duplicate_of_source || "—") + ")"
        )
      );
      main.appendChild(duplicateNote);
    }

    if (article.summary) {
      main.appendChild(makeElement("p", "summary", article.summary));
    }

    const actions = makeElement("div", "news-actions");
    const countLabel =
      article.comments_count === null || article.comments_count === undefined
        ? "N/A"
        : String(article.comments_count);
    actions.appendChild(
      makeElement("span", "comments-count", "Комментарии: " + countLabel)
    );
    const stub = makeElement("button", "comments-button", "Комментарии");
    stub.type = "button";
    stub.disabled = true;
    stub.title = "Раздел комментариев появится позже";
    actions.appendChild(stub);
    main.appendChild(actions);

    const thumb = makeElement("div", "thumb-placeholder");
    thumb.setAttribute("aria-label", "Место для будущих изображений");
    thumb.appendChild(makeElement("span", "", "Место для изображения"));

    card.appendChild(main);
    card.appendChild(thumb);
    return card;
  }

  function articleSignatureItem(article) {
    return [
      article.id,
      article.title,
      article.summary || "",
      article.display_date || "",
      Number(article.is_read || 0),
      article.comments_count === undefined ? null : article.comments_count,
      Boolean(article.has_images),
      article.reading_time_min === undefined
        ? null
        : article.reading_time_min,
      Number(article.text_length || 0),
      article.duplicate_of_id === undefined
        ? null
        : article.duplicate_of_id,
      article.duplicate_of_source || "",
    ];
  }

  function articlesSignature(articles) {
    if (!Array.isArray(articles)) {
      return "[]";
    }
    return JSON.stringify(articles.map(articleSignatureItem));
  }

  function renderArticles(articles) {
    if (!feed) {
      return;
    }
    const items = Array.isArray(articles) ? articles : [];
    renderedSignature = articlesSignature(items);
    selectedCardIndex = -1;
    feed.textContent = "";
    if (items.length === 0) {
      feed.appendChild(
        makeElement("p", "empty", "Статей пока нет. Нажмите «Обновить».")
      );
      return;
    }
    const fragment = document.createDocumentFragment();
    items.forEach(function (article) {
      fragment.appendChild(createArticleCard(article));
    });
    feed.appendChild(fragment);
  }

  async function getJson(url, options) {
    const response = await fetch(
      url,
      Object.assign({ cache: "no-store" }, options || {})
    );
    let data = null;
    try {
      data = await response.json();
    } catch (error) {
      data = null;
    }
    if (!response.ok) {
      const message =
        (data && (data.message || data.error)) || "HTTP " + response.status;
      const error = new Error(message);
      error.status = response.status;
      error.data = data;
      throw error;
    }
    return data;
  }

  async function loadArticles() {
    if (!feed) {
      return;
    }
    try {
      const query = window.location.search || "";
      const data = await getJson("/api/articles" + query);
      renderArticles(data.articles);
    } catch (error) {
      if (statusLine) {
        statusLine.textContent =
          "Статус: не удалось обновить список — " + error.message;
      }
    }
  }

  async function refreshFeedFromDb() {
    if (!feed || document.hidden) {
      return;
    }
    try {
      const query = window.location.search || "";
      const data = await getJson("/api/articles" + query);
      const articles =
        data && Array.isArray(data.articles) ? data.articles : [];
      if (articlesSignature(articles) === renderedSignature) {
        return;
      }
      const scrollY = window.scrollY || 0;
      renderArticles(articles);
      if ((window.scrollY || 0) !== scrollY) {
        window.scrollTo(0, scrollY);
      }
    } catch (error) {
      // Фоновое автообновление не должно мешать чтению.
    }
  }

  function scheduleAutoRefresh() {
    if (autoRefreshTimer !== null) {
      window.clearTimeout(autoRefreshTimer);
      autoRefreshTimer = null;
    }
    if (!feed || !(autoRefreshSeconds > 0)) {
      return;
    }
    autoRefreshTimer = window.setTimeout(async function () {
      autoRefreshTimer = null;
      await refreshFeedFromDb();
      scheduleAutoRefresh();
    }, autoRefreshSeconds * 1000);
  }

  async function loadClientSettings() {
    try {
      const data = await getJson("/api/settings");
      if (data) {
        if (typeof data.show_reading_time === "boolean") {
          showReadingTime = data.show_reading_time;
        }
        const auto = Number(data.auto_refresh_sec);
        if (
          Number.isInteger(auto) &&
          (auto === 0 || (auto >= 60 && auto <= 3600))
        ) {
          autoRefreshSeconds = auto;
        }
      }
    } catch (error) {
      // Настройки недоступны — используем значения по умолчанию.
    }
    if (feed) {
      if (
        renderedSignature === null &&
        feed.dataset &&
        feed.dataset.initialSignature !== undefined
      ) {
        renderedSignature = feed.dataset.initialSignature;
      }
      scheduleAutoRefresh();
    }
  }

  function setupFilterForm() {
    const form = document.getElementById("filter-form");
    if (!form) {
      return;
    }
    const select = document.getElementById("filter-source");
    const unread = document.getElementById("filter-unread");
    [select, unread].forEach(function (control) {
      if (!control) {
        return;
      }
      control.addEventListener("change", function () {
        if (typeof form.requestSubmit === "function") {
          form.requestSubmit();
        } else {
          form.submit();
        }
      });
    });
  }

  function schedulePoll(delay) {
    if (pollTimer !== null) {
      window.clearTimeout(pollTimer);
    }
    pollTimer = window.setTimeout(pollStatus, delay);
  }

  async function pollStatus() {
    pollTimer = null;
    if (!statusLine || !refreshButton) {
      return;
    }
    try {
      const status = await getJson("/api/status");
      const justFinished = wasRunning && !status.running;
      wasRunning = Boolean(status.running);
      renderStatus(status);
      if (justFinished) {
        await loadArticles();
      }
      if (status.running) {
        schedulePoll(700);
      }
    } catch (error) {
      statusLine.textContent =
        "Статус: ошибка соединения — " + error.message;
      if (wasRunning) {
        refreshButton.disabled = true;
        schedulePoll(1500);
      } else {
        refreshButton.disabled = false;
      }
    }
  }

  async function requestRefresh() {
    if (!refreshButton || !statusLine) {
      return;
    }
    refreshButton.disabled = true;
    statusLine.textContent = "Статус: идёт загрузка…";

    try {
      const response = await fetch("/api/refresh", {
        method: "POST",
        cache: "no-store",
      });
      let data = null;
      try {
        data = await response.json();
      } catch (error) {
        data = null;
      }
      if (response.status !== 202 && response.status !== 409) {
        throw new Error(
          (data && (data.message || data.error)) || "HTTP " + response.status
        );
      }
    } catch (error) {
      statusLine.textContent = "Статус: ошибка запуска — " + error.message;
      refreshButton.disabled = false;
      return;
    }

    // Даже если фоновая задача завершится до первого опроса, список обновится.
    wasRunning = true;
    schedulePoll(300);
  }

  async function loadImagePlaceholder(placeholder) {
    if (placeholder.dataset.loading === "1") {
      return;
    }
    const articleId = placeholder.dataset.articleId;
    const imageIndex = placeholder.dataset.imageIndex;
    if (!articleId || !imageIndex) {
      return;
    }
    const label = placeholder.querySelector("span");
    const detail = placeholder.querySelector("small");
    placeholder.dataset.loading = "1";
    placeholder.disabled = true;
    placeholder.classList.remove("is-error");
    if (label) {
      label.textContent = "Загрузка…";
    }
    try {
      const response = await fetch(
        "/api/image/" +
          encodeURIComponent(articleId) +
          "/" +
          encodeURIComponent(imageIndex),
        { cache: "no-store" }
      );
      if (!response.ok) {
        let message = "HTTP " + response.status;
        try {
          const data = await response.json();
          if (data && (data.message || data.error)) {
            message = data.message || data.error;
          }
        } catch (error) {
          // Ответ не JSON — оставляем HTTP-статус.
        }
        throw new Error(message);
      }
      const blob = await response.blob();
      const objectUrl = URL.createObjectURL(blob);
      const image = document.createElement("img");
      image.className = "article-image";
      image.alt = "Изображение " + imageIndex + " к статье";
      image.decoding = "async";
      image.addEventListener(
        "load",
        function () {
          URL.revokeObjectURL(objectUrl);
        },
        { once: true }
      );
      image.addEventListener(
        "error",
        function () {
          URL.revokeObjectURL(objectUrl);
        },
        { once: true }
      );
      image.src = objectUrl;
      if (placeholder.parentNode) {
        placeholder.parentNode.replaceChild(image, placeholder);
      }
    } catch (error) {
      delete placeholder.dataset.loading;
      placeholder.disabled = false;
      placeholder.classList.add("is-error");
      if (label) {
        label.textContent = "Не удалось загрузить изображение";
      }
      if (detail) {
        detail.textContent = error.message || "попробуйте ещё раз";
      }
    }
  }

  function setupImagePlaceholders() {
    const placeholders = document.querySelectorAll(".article-image-placeholder");
    placeholders.forEach(function (placeholder) {
      placeholder.addEventListener("click", function () {
        loadImagePlaceholder(placeholder);
      });
    });
  }

  function setupCommentsButton() {
    const buttons = document.querySelectorAll(
      "#load-comments-btn, #refresh-comments-btn"
    );
    if (!buttons.length) {
      return;
    }
    const errorLine = document.getElementById("comments-error");
    buttons.forEach(function (button) {
      const originalLabel = button.textContent;
      button.addEventListener("click", async function () {
        const articleId = button.dataset.articleId;
        const force = button.dataset.force === "1";
        button.disabled = true;
        button.textContent = "Загрузка…";
        if (errorLine) {
          errorLine.textContent = "";
        }
        try {
          await getJson(
            "/api/article/" +
              encodeURIComponent(String(articleId)) +
              "/comments" +
              (force ? "?force=1" : ""),
            { method: "POST" }
          );
          window.location.reload();
        } catch (error) {
          button.disabled = false;
          button.textContent = originalLabel;
          if (errorLine) {
            errorLine.textContent =
              "Не удалось загрузить комментарии: " + error.message;
          }
        }
      });
    });
  }

  function setupArticleRefreshButton() {
    const button = document.getElementById("refresh-article-btn");
    if (!button) {
      return;
    }
    const status = document.getElementById("article-refresh-status");
    const originalLabel = button.textContent;
    button.addEventListener("click", async function () {
      const articleId = button.dataset.articleId;
      button.disabled = true;
      button.textContent = "Обновление…";
      if (status) {
        status.textContent = "";
        status.classList.remove("is-error");
      }
      try {
        await getJson(
          "/api/article/" +
            encodeURIComponent(String(articleId)) +
            "/refresh",
          { method: "POST" }
        );
        window.location.reload();
      } catch (error) {
        button.disabled = false;
        button.textContent = originalLabel;
        if (status) {
          status.textContent =
            "Не удалось обновить статью: " + error.message;
          status.classList.add("is-error");
        }
      }
    });
  }

  function fallbackCopyText(text) {
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.setAttribute("readonly", "");
    textarea.style.position = "fixed";
    textarea.style.top = "-1000px";
    textarea.style.opacity = "0";
    document.body.appendChild(textarea);
    textarea.select();
    let copied = false;
    try {
      copied = document.execCommand("copy");
    } catch (error) {
      copied = false;
    }
    document.body.removeChild(textarea);
    if (!copied) {
      throw new Error("буфер обмена недоступен");
    }
  }

  async function copyTextToClipboard(text) {
    if (
      navigator.clipboard &&
      typeof navigator.clipboard.writeText === "function"
    ) {
      try {
        await navigator.clipboard.writeText(text);
        return;
      } catch (error) {
        // Доступ к Clipboard API запрещён — используем фолбэк.
      }
    }
    fallbackCopyText(text);
  }

  function setupCopyMarkdownButton() {
    const button = document.getElementById("copy-markdown-btn");
    if (!button) {
      return;
    }
    const status = document.getElementById("copy-markdown-status");
    const articleId = button.dataset.articleId;
    const originalLabel = button.textContent;
    button.addEventListener("click", async function () {
      if (!articleId) {
        return;
      }
      button.disabled = true;
      button.textContent = "Копирование…";
      if (status) {
        status.textContent = "";
        status.classList.remove("is-error");
      }
      try {
        const response = await fetch(
          "/api/article/" +
            encodeURIComponent(String(articleId)) +
            "/export?format=markdown",
          { cache: "no-store" }
        );
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        const text = await response.text();
        await copyTextToClipboard(text);
        button.textContent = "Скопировано";
        if (status) {
          status.textContent = "Скопировано";
        }
        window.setTimeout(function () {
          button.textContent = originalLabel;
          if (status) {
            status.textContent = "";
          }
        }, 2000);
      } catch (error) {
        button.textContent = originalLabel;
        if (status) {
          status.textContent = "Не удалось скопировать: " + error.message;
          status.classList.add("is-error");
        }
      } finally {
        button.disabled = false;
      }
    });
  }

  function setupCommentsAnchor() {
    const links = document.querySelectorAll('a[href="#comments"]');
    links.forEach(function (link) {
      link.addEventListener("click", function (event) {
        const target = document.getElementById("comments");
        if (!target) {
          return;
        }
        event.preventDefault();
        if (typeof target.scrollIntoView === "function") {
          target.scrollIntoView({ behavior: "smooth", block: "start" });
        } else {
          window.location.hash = "#comments";
        }
      });
    });
  }

  function feedSignature() {
    if (!feed) {
      return "";
    }
    return Array.from(feed.querySelectorAll("[data-article-id]"))
      .map(function (card) {
        return card.dataset.articleId;
      })
      .join(",");
  }

  function saveFeedScroll() {
    if (!feed) {
      return;
    }
    try {
      window.sessionStorage.setItem(
        FEED_SCROLL_KEY,
        JSON.stringify({ y: window.scrollY || 0, signature: feedSignature() })
      );
    } catch (error) {
      // sessionStorage может быть недоступен.
    }
  }

  function setupHelpModal() {
    const overlay = document.createElement("div");
    overlay.id = "help-modal";
    overlay.className = "help-modal-overlay";
    overlay.hidden = true;
    overlay.innerHTML = HELP_MODAL_HTML;
    overlay.addEventListener("click", function (event) {
      if (event.target === overlay) {
        closeHelpModal();
      }
    });
    const closeButton = overlay.querySelector(".help-modal-close");
    if (closeButton) {
      closeButton.addEventListener("click", closeHelpModal);
    }
    document.body.appendChild(overlay);
    helpModal = overlay;
  }

  function openHelpModal() {
    if (!helpModal) {
      setupHelpModal();
    }
    if (!helpModal) {
      return;
    }
    helpModalLastFocus = document.activeElement;
    helpModal.hidden = false;
    const closeButton = helpModal.querySelector(".help-modal-close");
    if (closeButton && typeof closeButton.focus === "function") {
      closeButton.focus();
    }
  }

  function closeHelpModal() {
    if (!helpModal || helpModal.hidden) {
      return;
    }
    helpModal.hidden = true;
    if (
      helpModalLastFocus &&
      typeof helpModalLastFocus.focus === "function" &&
      document.contains(helpModalLastFocus)
    ) {
      helpModalLastFocus.focus();
    }
    helpModalLastFocus = null;
  }

  function toggleHelpModal() {
    if (helpModal && !helpModal.hidden) {
      closeHelpModal();
    } else {
      openHelpModal();
    }
  }

  function isEditableTarget(target) {
    if (!target || typeof target !== "object") {
      return false;
    }
    const tag = target.tagName ? String(target.tagName).toUpperCase() : "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
      return true;
    }
    if (target.isContentEditable) {
      return true;
    }
    if (typeof target.closest === "function") {
      const editable = target.closest("[contenteditable]");
      if (editable) {
        const value = editable.getAttribute("contenteditable");
        if (value === "" || value === "true" || value === "plaintext-only") {
          return true;
        }
      }
    }
    return false;
  }

  function isInteractiveTarget(target) {
    if (!target || typeof target.closest !== "function") {
      return false;
    }
    return Boolean(
      target.closest(
        'button, a[href], input, select, textarea, summary, [role="button"]'
      )
    );
  }

  function feedCards() {
    if (!feed) {
      return [];
    }
    return Array.from(feed.querySelectorAll(".news-card"));
  }

  function selectFeedCard(index) {
    const cards = feedCards();
    if (!cards.length) {
      return;
    }
    const next = Math.max(0, Math.min(cards.length - 1, index));
    cards.forEach(function (card, cardIndex) {
      card.classList.toggle("is-keyboard-selected", cardIndex === next);
    });
    selectedCardIndex = next;
    const card = cards[next];
    card.tabIndex = -1;
    if (typeof card.focus === "function") {
      card.focus({ preventScroll: true });
    }
    if (typeof card.scrollIntoView === "function") {
      card.scrollIntoView({ block: "nearest" });
    }
  }

  function openSelectedCard() {
    const cards = feedCards();
    if (selectedCardIndex < 0 || selectedCardIndex >= cards.length) {
      return;
    }
    const articleId = cards[selectedCardIndex].dataset.articleId;
    if (!articleId) {
      return;
    }
    window.location.href = "/article/" + encodeURIComponent(articleId);
  }

  function articleSections() {
    const content = document.querySelector(".article-content");
    if (!content) {
      return [];
    }
    return Array.from(
      content.querySelectorAll("p, h2, h3, h4, blockquote, pre, ul, ol, table")
    );
  }

  function scrollArticleSection(step) {
    const sections = articleSections();
    if (!sections.length) {
      window.scrollBy(0, step > 0 ? window.innerHeight * 0.8 : -window.innerHeight * 0.8);
      return;
    }
    let next = articleSectionIndex;
    if (next < 0 || next >= sections.length) {
      const marker = (window.scrollY || 0) + 80;
      if (step > 0) {
        next = sections.findIndex(function (section) {
          return section.getBoundingClientRect().top + (window.scrollY || 0) > marker;
        });
        if (next === -1) {
          next = sections.length - 1;
        }
      } else {
        next = 0;
        sections.forEach(function (section, index) {
          const top =
            section.getBoundingClientRect().top + (window.scrollY || 0);
          if (top < marker - 8) {
            next = index;
          }
        });
      }
    } else {
      next = Math.max(
        0,
        Math.min(sections.length - 1, next + step)
      );
    }
    articleSectionIndex = next;
    const section = sections[next];
    if (typeof section.scrollIntoView === "function") {
      section.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  function setupKeyboardShortcuts() {
    document.addEventListener("keydown", function (event) {
      if (event.defaultPrevented) {
        return;
      }
      if (event.key === "Escape" && helpModal && !helpModal.hidden) {
        event.preventDefault();
        closeHelpModal();
        return;
      }
      if (event.ctrlKey || event.metaKey || event.altKey) {
        return;
      }
      if (isEditableTarget(event.target)) {
        return;
      }
      if (event.key === "?") {
        event.preventDefault();
        toggleHelpModal();
        return;
      }
      if (helpModal && !helpModal.hidden) {
        return;
      }

      const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
      const cards = feedCards();
      if (feed && cards.length) {
        if (key === "j") {
          event.preventDefault();
          selectFeedCard(selectedCardIndex < 0 ? 0 : selectedCardIndex + 1);
          return;
        }
        if (key === "k") {
          event.preventDefault();
          selectFeedCard(selectedCardIndex < 0 ? 0 : selectedCardIndex - 1);
          return;
        }
        if (key === "o" || (key === "Enter" && !isInteractiveTarget(event.target))) {
          if (selectedCardIndex >= 0 && selectedCardIndex < cards.length) {
            event.preventDefault();
            openSelectedCard();
            return;
          }
        }
        if (key === "r") {
          event.preventDefault();
          if (refreshButton && !refreshButton.disabled) {
            requestRefresh();
          }
          return;
        }
        return;
      }

      if (document.querySelector(".article-page")) {
        if (key === "j") {
          event.preventDefault();
          scrollArticleSection(1);
          return;
        }
        if (key === "k") {
          event.preventDefault();
          scrollArticleSection(-1);
          return;
        }
        if (key === "r") {
          event.preventDefault();
          const refreshArticleButton =
            document.getElementById("refresh-article-btn");
          if (refreshArticleButton && !refreshArticleButton.disabled) {
            refreshArticleButton.click();
          }
          return;
        }
        if (key === "c") {
          event.preventDefault();
          const comments = document.getElementById("comments");
          if (comments) {
            if (typeof comments.scrollIntoView === "function") {
              comments.scrollIntoView({ behavior: "smooth", block: "start" });
            } else {
              window.location.hash = "#comments";
            }
          }
          return;
        }
      }
    });
  }

  function setupFeedScroll() {
    if (!feed) {
      return;
    }
    document.addEventListener("click", function (event) {
      const target = event.target;
      const link =
        target && typeof target.closest === "function"
          ? target.closest('a[href^="/article/"]')
          : null;
      if (link) {
        saveFeedScroll();
      }
    });
    try {
      const raw = window.sessionStorage.getItem(FEED_SCROLL_KEY);
      if (!raw) {
        return;
      }
      window.sessionStorage.removeItem(FEED_SCROLL_KEY);
      const saved = JSON.parse(raw);
      if (!saved || typeof saved.y !== "number") {
        return;
      }
      if (saved.signature && saved.signature !== feedSignature()) {
        return;
      }
      window.scrollTo(0, saved.y);
    } catch (error) {
      // Недоступный sessionStorage или битый JSON — просто не восстанавливаем.
    }
  }

  function setupMarkAllReadButton() {
    const button = document.getElementById("mark-all-read-btn");
    if (!button) {
      return;
    }
    button.addEventListener("click", async function () {
      button.disabled = true;
      try {
        await getJson("/api/articles/read-all", { method: "POST" });
        await loadArticles();
      } catch (error) {
        if (statusLine) {
          statusLine.textContent =
            "Статус: не удалось отметить прочитанными — " + error.message;
        }
      } finally {
        button.disabled = false;
      }
    });
  }

  function setupBehaviorSettings() {
    const form = document.getElementById("behavior-settings-form");
    if (!form) {
      return;
    }
    const autoSelect = document.getElementById("setting-auto-refresh");
    const readingCheckbox = document.getElementById(
      "setting-show-reading-time"
    );
    const pauseSelect = document.getElementById("setting-polite-pause");
    const status = document.getElementById("behavior-settings-status");
    const button = form.querySelector('button[type="submit"]');
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      const payload = {
        auto_refresh_sec: Number(autoSelect ? autoSelect.value : 0),
        show_reading_time: Boolean(readingCheckbox && readingCheckbox.checked),
        polite_pause_sec: Number(pauseSelect ? pauseSelect.value : 0),
      };
      if (button) {
        button.disabled = true;
      }
      if (status) {
        status.textContent = "Сохранение…";
        status.classList.remove("is-error");
      }
      try {
        await getJson("/api/settings", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (status) {
          status.textContent = "Сохранено";
        }
      } catch (error) {
        if (status) {
          status.textContent = "Ошибка: " + error.message;
          status.classList.add("is-error");
        }
      } finally {
        if (button) {
          button.disabled = false;
        }
      }
    });
  }

  function formatBytes(value) {
    const number = Number(value || 0);
    if (!isFinite(number) || number < 1024) {
      return Math.max(0, Math.round(number || 0)) + " Б";
    }
    let amount = number;
    const units = ["КБ", "МБ", "ГБ"];
    for (let i = 0; i < units.length; i += 1) {
      amount /= 1024;
      if (amount < 1024 || i === units.length - 1) {
        return amount.toFixed(1) + " " + units[i];
      }
    }
    return number + " Б";
  }

  function setupDataSettings() {
    const form = document.getElementById("cleanup-settings-form");
    if (!form) {
      return;
    }
    const fields = [
      ["setting-article-retention-days", "article_retention_days", 3650],
      ["setting-image-cache-ttl-days", "image_cache_ttl_days", 3650],
      ["setting-image-cache-max-mb", "image_cache_max_mb", 1000000],
      ["setting-fetch-log-max-entries", "fetch_log_max_entries", 1000000],
    ];
    const status = document.getElementById("cleanup-settings-status");
    const saveButton = form.querySelector('button[type="submit"]');
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      const payload = {};
      for (let i = 0; i < fields.length; i += 1) {
        const field = fields[i];
        const input = document.getElementById(field[0]);
        const value = Number(input ? input.value : 0);
        if (
          !Number.isInteger(value) ||
          value < 0 ||
          value > field[2]
        ) {
          if (status) {
            status.textContent =
              "Введите целое число от 0 до " + field[2];
            status.classList.add("is-error");
          }
          return;
        }
        payload[field[1]] = value;
      }
      if (saveButton) {
        saveButton.disabled = true;
      }
      if (status) {
        status.textContent = "Сохранение…";
        status.classList.remove("is-error");
      }
      try {
        await getJson("/api/settings", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (status) {
          status.textContent = "Сохранено";
        }
      } catch (error) {
        if (status) {
          status.textContent = "Ошибка: " + error.message;
          status.classList.add("is-error");
        }
      } finally {
        if (saveButton) {
          saveButton.disabled = false;
        }
      }
    });

    const cleanupButton = document.getElementById("run-cleanup-btn");
    const cleanupStatus = document.getElementById("cleanup-status");
    if (cleanupButton) {
      const originalLabel = cleanupButton.textContent;
      cleanupButton.addEventListener("click", async function () {
        cleanupButton.disabled = true;
        cleanupButton.textContent = "Очистка…";
        if (cleanupStatus) {
          cleanupStatus.textContent = "";
          cleanupStatus.classList.remove("is-error");
        }
        try {
          const data = await getJson("/api/maintenance/cleanup", {
            method: "POST",
          });
          if (cleanupStatus) {
            cleanupStatus.textContent =
              "Удалено статей: " +
              String((data && data.articles_deleted) || 0) +
              ", файлов кэша: " +
              String((data && data.image_cache_files_deleted) || 0) +
              ", записей журнала: " +
              String((data && data.fetch_log_deleted) || 0) +
              ", освобождено: " +
              formatBytes(data && data.bytes_freed);
          }
        } catch (error) {
          if (cleanupStatus) {
            cleanupStatus.textContent = "Ошибка очистки: " + error.message;
            cleanupStatus.classList.add("is-error");
          }
        } finally {
          cleanupButton.disabled = false;
          cleanupButton.textContent = originalLabel;
        }
      });
    }
  }

  function setupDedupSettings() {
    const form = document.getElementById("dedup-settings-form");
    if (form) {
      const enabled = document.getElementById("setting-dedup-enabled");
      const threshold = document.getElementById("setting-dedup-threshold");
      const windowInput = document.getElementById(
        "setting-dedup-window-hours"
      );
      const status = document.getElementById("dedup-settings-status");
      const button = form.querySelector('button[type="submit"]');
      form.addEventListener("submit", async function (event) {
        event.preventDefault();
        const thresholdValue = Number(threshold ? threshold.value : 0);
        const windowValue = Number(windowInput ? windowInput.value : 0);
        if (
          !isFinite(thresholdValue) ||
          thresholdValue <= 0 ||
          thresholdValue > 1
        ) {
          if (status) {
            status.textContent = "Порог сходства должен быть от 0.01 до 1";
            status.classList.add("is-error");
          }
          return;
        }
        if (
          !Number.isInteger(windowValue) ||
          windowValue < 1 ||
          windowValue > 720
        ) {
          if (status) {
            status.textContent = "Окно должно быть целым числом от 1 до 720";
            status.classList.add("is-error");
          }
          return;
        }
        if (button) {
          button.disabled = true;
        }
        if (status) {
          status.textContent = "Сохранение…";
          status.classList.remove("is-error");
        }
        try {
          await getJson("/api/settings", {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              dedup_enabled: Boolean(enabled && enabled.checked),
              dedup_similarity_threshold: thresholdValue,
              dedup_window_hours: windowValue,
            }),
          });
          if (status) {
            status.textContent = "Сохранено";
          }
        } catch (error) {
          if (status) {
            status.textContent = "Ошибка: " + error.message;
            status.classList.add("is-error");
          }
        } finally {
          if (button) {
            button.disabled = false;
          }
        }
      });
    }

    const dedupButton = document.getElementById("run-dedup-btn");
    const dedupStatus = document.getElementById("dedup-status");
    if (dedupButton) {
      const originalLabel = dedupButton.textContent;
      dedupButton.addEventListener("click", async function () {
        dedupButton.disabled = true;
        dedupButton.textContent = "Пересчёт…";
        if (dedupStatus) {
          dedupStatus.textContent = "";
          dedupStatus.classList.remove("is-error");
        }
        try {
          const data = await getJson("/api/maintenance/dedup", {
            method: "POST",
          });
          if (dedupStatus) {
            dedupStatus.textContent =
              "Проверено: " +
              String((data && data.checked) || 0) +
              ", обновлено: " +
              String((data && data.updated) || 0);
          }
        } catch (error) {
          if (dedupStatus) {
            dedupStatus.textContent = "Ошибка пересчёта: " + error.message;
            dedupStatus.classList.add("is-error");
          }
        } finally {
          dedupButton.disabled = false;
          dedupButton.textContent = originalLabel;
        }
      });
    }

    const backupButton = document.getElementById("create-backup-btn");
    const backupStatus = document.getElementById("backup-status");
    if (backupButton) {
      const originalLabel = backupButton.textContent;
      backupButton.addEventListener("click", async function () {
        backupButton.disabled = true;
        backupButton.textContent = "Создание копии…";
        if (backupStatus) {
          backupStatus.textContent = "";
          backupStatus.classList.remove("is-error");
        }
        try {
          const data = await getJson("/api/maintenance/backup", {
            method: "POST",
          });
          if (backupStatus) {
            backupStatus.textContent =
              "Создана копия: " +
              String((data && (data.filename || data.name)) || "—") +
              " (" +
              formatBytes(data && data.size_bytes) +
              "), удалено старых: " +
              String((data && data.deleted) || 0);
          }
        } catch (error) {
          if (backupStatus) {
            backupStatus.textContent =
              "Ошибка резервного копирования: " + error.message;
            backupStatus.classList.add("is-error");
          }
        } finally {
          backupButton.disabled = false;
          backupButton.textContent = originalLabel;
        }
      });
    }
  }

  function setupSourceSettings() {
    const forms = document.querySelectorAll(".source-limit-form");
    const deleteButtons = document.querySelectorAll(".delete-source-button");
    if (!forms.length && !deleteButtons.length) {
      return;
    }
    forms.forEach(function (form) {
      const input = form.querySelector('input[name="fetch_limit"]');
      const status = form.querySelector(".source-limit-status");
      const button = form.querySelector('button[type="submit"]');
      if (!input || !status) {
        return;
      }
      form.addEventListener("submit", async function (event) {
        event.preventDefault();
        const value = Number(input.value);
        if (!Number.isInteger(value) || value < 0 || value > 50) {
          status.textContent = "Введите целое число от 0 до 50";
          return;
        }
        if (button) {
          button.disabled = true;
        }
        status.textContent = "Сохранение…";
        try {
          const data = await getJson(
            "/api/sources/" + encodeURIComponent(String(form.dataset.sourceId)),
            {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ fetch_limit: value }),
            }
          );
          const saved = data && data.fetch_limit;
          const savedValue = saved === undefined ? value : saved;
          status.textContent = "Сохранено: " + savedValue;
          const disabled = Number(savedValue) === 0;
          form.classList.toggle("is-disabled", disabled);
          const badge = form.querySelector(".source-disabled-badge");
          if (badge) {
            badge.hidden = !disabled;
          }
        } catch (error) {
          status.textContent = "Ошибка: " + error.message;
        } finally {
          if (button) {
            button.disabled = false;
          }
        }
      });
    });

    deleteButtons.forEach(function (button) {
      button.addEventListener("click", async function () {
        const sourceId = button.dataset.sourceId;
        const sourceName = button.dataset.sourceName || sourceId;
        if (
          !window.confirm(
            "Точно удалить источник «" + sourceName + "» и все его статьи?"
          )
        ) {
          return;
        }
        const form =
          typeof button.closest === "function"
            ? button.closest(".source-limit-form")
            : null;
        const status = form
          ? form.querySelector(".source-limit-status")
          : null;
        button.disabled = true;
        if (status) {
          status.textContent = "Удаление…";
        }
        try {
          await getJson(
            "/api/sources/" +
              encodeURIComponent(String(sourceId)) +
              "?confirm=1",
            { method: "DELETE" }
          );
          window.location.reload();
        } catch (error) {
          button.disabled = false;
          if (status) {
            status.textContent = "Ошибка: " + error.message;
          }
        }
      });
    });
  }

  function setupAddSourceForm() {
    const form = document.getElementById("add-source-form");
    if (!form) {
      return;
    }
    const status = document.getElementById("add-source-status");
    const submit = form.querySelector('button[type="submit"]');
    function showStatus(text, isError) {
      if (!status) {
        return;
      }
      status.textContent = text;
      status.classList.toggle("is-error", Boolean(isError));
    }
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      const data = new FormData(form);
      const payload = {
        name: String(data.get("name") || "").trim(),
        rss_url: String(data.get("rss_url") || "").trim(),
        site_url: String(data.get("site_url") || "").trim(),
        fetch_limit: Number(data.get("fetch_limit")),
      };
      if (!payload.name) {
        showStatus("Укажите название источника", true);
        return;
      }
      if (!payload.rss_url) {
        showStatus("Укажите RSS URL", true);
        return;
      }
      if (
        !Number.isInteger(payload.fetch_limit) ||
        payload.fetch_limit < 0 ||
        payload.fetch_limit > 50
      ) {
        showStatus("Введите целое число от 0 до 50", true);
        return;
      }
      if (submit) {
        submit.disabled = true;
      }
      showStatus("Добавление…", false);
      try {
        const response = await getJson("/api/sources", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        showStatus(
          "Источник добавлен: " +
            ((response && response.source && response.source.name) ||
              payload.name),
          false
        );
        form.reset();
        window.location.reload();
      } catch (error) {
        showStatus("Ошибка: " + error.message, true);
      } finally {
        if (submit) {
          submit.disabled = false;
        }
      }
    });
  }

  function setupImportSourcesForm() {
    const form = document.getElementById("import-sources-form");
    if (!form) {
      return;
    }
    const fileInput = document.getElementById("import-sources-file");
    const reportBox = document.getElementById("import-sources-report");
    const submit = form.querySelector('button[type="submit"]');
    function renderReport(data) {
      if (!reportBox) {
        return;
      }
      reportBox.textContent = "";
      const report = (data && data.report) || data || {};
      const summary = makeElement(
        "p",
        "import-report-summary",
        "Добавлено: " +
          String(report.added || 0) +
          ", дублей пропущено: " +
          String(
            report.duplicates === undefined
              ? report.skipped || 0
              : report.duplicates
          ) +
          ", ошибок: " +
          String((report.errors || []).length)
      );
      reportBox.appendChild(summary);
      const errors = Array.isArray(report.errors) ? report.errors : [];
      if (errors.length > 0) {
        const list = document.createElement("ul");
        list.className = "import-report-errors";
        errors.forEach(function (item) {
          const row = document.createElement("li");
          const index = item && item.index !== undefined ? item.index : "?";
          const message = (item && item.error) || "неизвестная ошибка";
          row.textContent = "Строка " + index + ": " + message;
          list.appendChild(row);
        });
        reportBox.appendChild(list);
      }
      if (Number(report.added || 0) > 0) {
        const reload = makeElement(
          "button",
          "secondary-button import-reload-button",
          "Обновить список источников"
        );
        reload.type = "button";
        reload.addEventListener("click", function () {
          window.location.reload();
        });
        reportBox.appendChild(reload);
      }
    }
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      const file =
        fileInput && fileInput.files && fileInput.files.length > 0
          ? fileInput.files[0]
          : null;
      if (!file) {
        renderReport({
          added: 0,
          duplicates: 0,
          errors: [{ index: "—", error: "выберите файл OPML или JSON" }],
        });
        return;
      }
      const body = new FormData();
      body.append("file", file, file.name);
      if (submit) {
        submit.disabled = true;
      }
      if (reportBox) {
        reportBox.textContent = "Импорт…";
      }
      try {
        const data = await getJson("/api/sources/import", {
          method: "POST",
          body: body,
        });
        renderReport(data);
      } catch (error) {
        if (reportBox) {
          reportBox.textContent = "Ошибка импорта: " + error.message;
          reportBox.classList.add("is-error");
        }
      } finally {
        if (submit) {
          submit.disabled = false;
        }
      }
    });
  }

  function currentAppVersion() {
    const script = document.querySelector('script[src^="/static/app.js"]');
    if (!script) {
      return "";
    }
    try {
      const url = new URL(script.src, window.location.origin);
      return url.searchParams.get("v") || "";
    } catch (error) {
      return "";
    }
  }

  function setupServiceWorker() {
    if (!("serviceWorker" in navigator)) {
      return;
    }
    if (!window.isSecureContext) {
      return;
    }
    const host = window.location.hostname;
    const isLocal =
      host === "localhost" || host === "127.0.0.1" || host === "::1";
    if (window.location.protocol !== "https:" && !isLocal) {
      return;
    }
    const version = currentAppVersion();
    const swUrl =
      "/static/sw.js" + (version ? "?v=" + encodeURIComponent(version) : "");
    function register() {
      navigator.serviceWorker.register(swUrl).catch(function () {
        // Ошибка регистрации не должна ломать интерфейс.
      });
    }
    if (document.readyState === "complete") {
      register();
    } else {
      window.addEventListener("load", register, { once: true });
    }
  }

  async function init() {
    setupServiceWorker();
    setupThemeToggle();
    setupFontSizeControl();
    setupKeyboardShortcuts();
    setupFeedScroll();
    if (netstatLine) {
      await pollNetstat();
      window.setInterval(pollNetstat, 2000);
    }
    setupImagePlaceholders();
    setupCommentsButton();
    setupArticleRefreshButton();
    setupCopyMarkdownButton();
    setupCommentsAnchor();
    setupMarkAllReadButton();
    setupFilterForm();
    setupBehaviorSettings();
    setupDataSettings();
    setupDedupSettings();
    setupSourceSettings();
    setupAddSourceForm();
    setupImportSourcesForm();
    await loadClientSettings();
    if (feed) {
      window.addEventListener("pageshow", function (event) {
        if (event.persisted) {
          loadArticles();
        }
      });
    }
    if (!refreshButton || !statusLine) {
      return;
    }
    refreshButton.addEventListener("click", requestRefresh);
    try {
      const status = await getJson("/api/status");
      wasRunning = Boolean(status.running);
      renderStatus(status);
      if (status.running) {
        schedulePoll(500);
      }
    } catch (error) {
      statusLine.textContent =
        "Статус: ошибка соединения — " + error.message;
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
