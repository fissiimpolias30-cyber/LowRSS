(function () {
  "use strict";

  const refreshButton = document.getElementById("refresh-btn");
  const statusLine = document.getElementById("refresh-status");
  const lastResultLine = document.getElementById("last-result");
  const feed = document.getElementById("feed");

  let wasRunning = false;
  let pollTimer = null;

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
    statusLine.textContent = statusText(status);
    lastResultLine.textContent = lastResultText(status.last_result);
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
    const card = makeElement("article", "news-card");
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

    const title = makeElement("h2", "news-title");
    const link = makeElement("a", "", article.title || article.url || "Без заголовка");
    link.href = safeHttpUrl(article.url);
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    title.appendChild(link);

    main.appendChild(meta);
    main.appendChild(title);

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

  function renderArticles(articles) {
    feed.textContent = "";
    if (!Array.isArray(articles) || articles.length === 0) {
      feed.appendChild(
        makeElement("p", "empty", "Статей пока нет. Нажмите «Обновить».")
      );
      return;
    }
    const fragment = document.createDocumentFragment();
    articles.forEach(function (article) {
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
    try {
      const data = await getJson("/api/articles");
      renderArticles(data.articles);
    } catch (error) {
      statusLine.textContent =
        "Статус: не удалось обновить список — " + error.message;
    }
  }

  function schedulePoll(delay) {
    if (pollTimer !== null) {
      window.clearTimeout(pollTimer);
    }
    pollTimer = window.setTimeout(pollStatus, delay);
  }

  async function pollStatus() {
    pollTimer = null;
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

  async function init() {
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
