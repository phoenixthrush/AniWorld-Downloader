/* Library tree.
 *
 * location -> series/movies -> title folders -> seasons/episodes of one title
 */

(function () {
  const tree = document.getElementById("libraryTree");
  const refreshBtn = document.getElementById("libraryRefresh");

  let locations = [];

  function locationQuery(location) {
    const params = new URLSearchParams();
    if (location.custom_path_id) params.set("path_id", location.custom_path_id);
    if (location.lang_folder) params.set("lang_folder", location.lang_folder);
    return params.toString();
  }

  function locationName(location) {
    return location.lang_folder
      ? `${location.label} / ${location.lang_folder}`
      : location.label;
  }

  function message(text) {
    return `<div class="empty-state">${esc(text)}</div>`;
  }

  function escAttr(value) {
    return esc(value).replaceAll('"', "&quot;").replaceAll("\r", "&#13;");
  }

  function seasonLabel(key) {
    return key === "movie"
      ? t("library.movies", "Movies")
      : `${t("index.season", "Season")} ${esc(key)}`;
  }

  /* ===== Level 1: locations ===== */
  async function load() {
    tree.innerHTML = message(t("common.loading", "Loading..."));
    try {
      const data = await apiFetch("/api/library/locations");
      locations = data.locations || [];
    } catch (error) {
      tree.innerHTML = message(t("library.load_failed", "Failed to load library."));
      return;
    }

    if (!locations.length) {
      tree.innerHTML = message(t("library.empty", "No downloaded content found."));
      return;
    }

    tree.innerHTML = locations
      .map(
        (location, index) => `
        <div class="library-node" data-location="${index}">
          <div class="library-row" data-toggle="location">
            <div class="library-row-left">
              <span class="arrow">&#9654;</span>
              <span class="library-name">${esc(locationName(location))}</span>
            </div>
            <div class="library-row-right">
              <span class="library-sub">${esc(location.path)}</span>
            </div>
          </div>
          <div class="library-children" data-level="types"></div>
        </div>`
      )
      .join("");
  }

  function renderTitles(titles) {
    return titles
      .map(
        (folder) => `
        <div class="library-node" data-folder="${escAttr(folder)}">
          <div class="library-row" data-toggle="title">
            <div class="library-row-left">
              <span class="arrow">&#9654;</span>
              <span class="library-name">${esc(folder)}</span>
            </div>
            <div class="library-row-right">
              <span class="library-sub" data-summary></span>
              <button class="icon-btn" data-delete="title" title="${t("common.delete", "Delete")}">&times;</button>
            </div>
          </div>
          <div class="library-children" data-level="title"></div>
        </div>`
      )
      .join("");
  }

  /* ===== Level 2: series / movies ===== */
  async function loadTypes(node) {
    const location = locations[Number(node.dataset.location)];
    const container = node.querySelector('[data-level="types"]');
    container.innerHTML = message(t("common.loading", "Loading..."));

    let titles = [];
    try {
      const data = await apiFetch(`/api/library/titles?${locationQuery(location)}`);
      titles = data.titles || [];
    } catch (error) {
      container.innerHTML = message(t("common.failed", "Failed"));
      return;
    }

    if (!titles.length) {
      container.innerHTML = message(t("library.no_titles", "This folder is empty."));
      return;
    }

    const series = titles
      .filter((entry) => (entry.categories || []).includes("series"))
      .map((entry) => entry.folder);
    const movies = titles
      .filter((entry) => (entry.categories || []).includes("movies"))
      .map((entry) => entry.folder);

    const sections = [
      { key: "series", label: t("library.series", "Series"), titles: series },
      { key: "movies", label: t("library.movies", "Movies"), titles: movies }
    ].filter((section) => section.titles.length);

    container.innerHTML = sections
      .map(
        (section) => `
        <div class="library-node" data-type="${esc(section.key)}">
          <div class="library-row" data-toggle="type">
            <div class="library-row-left">
              <span class="arrow">&#9654;</span>
              <span class="library-name">${esc(section.label)}</span>
            </div>
            <div class="library-row-right">
              <span class="library-sub">${section.titles.length}</span>
            </div>
          </div>
          <div class="library-children" data-level="titles">${renderTitles(section.titles)}</div>
        </div>`
      )
      .join("");
  }

  /* ===== Level 3: seasons, episodes and movies of one title ===== */
  async function loadTitle(node) {
    const locationNode = node.closest("[data-location]");
    const location = locations[Number(locationNode.dataset.location)];
    const container = node.querySelector('[data-level="title"]');
    const folder = node.dataset.folder;
    container.innerHTML = message(t("common.loading", "Loading..."));

    let details;
    try {
      const query = locationQuery(location);
      const encodedFolder = encodeURIComponent(folder);
      details = await apiFetch(
        `/api/library/title?folder=${encodedFolder}${query ? `&${query}` : ""}`
      );
    } catch (error) {
      container.innerHTML = message(t("common.failed", "Failed"));
      return;
    }

    const summary = node.querySelector("[data-summary]");
    if (summary) {
      summary.textContent = `${details.total_episodes} ${t("library.episodes", "ep")} | ${formatSize(details.total_size)}`;
    }

    const seasonKeys = Object.keys(details.seasons).sort((a, b) => {
      if (a === "movie") return 1;
      if (b === "movie") return -1;
      return Number(a) - Number(b);
    });
    if (!seasonKeys.length) {
      container.innerHTML = message(t("library.no_titles", "This folder is empty."));
      return;
    }

    container.innerHTML = seasonKeys
      .map((key) => {
        const episodes = details.seasons[key];
        const size = episodes.reduce((total, episode) => total + episode.size, 0);
        const count = episodes.filter((episode) => episode.is_video !== false).length;

        const rows = episodes
          .map((episode) => {
            const file = episode.movie_path || episode.file;
            return `
            <div class="library-episode" data-episode="${episode.episode}" data-movie-id="${episode.movie_id || ""}">
              <span class="library-ep-num">E${String(episode.episode).padStart(3, "0")}</span>
              <span class="library-ep-file" title="${escAttr(file)}">${esc(file)}</span>
              <span class="library-ep-size">${formatSize(episode.size)}</span>
              <button class="icon-btn" data-delete="episode" title="${t("common.delete", "Delete")}">&times;</button>
            </div>`;
          })
          .join("");

        return `
          <div class="library-node" data-season="${esc(key)}">
            <div class="library-row" data-toggle="season">
              <div class="library-row-left">
                <span class="arrow">&#9654;</span>
                <span class="library-name">${seasonLabel(key)}</span>
              </div>
              <div class="library-row-right">
                <span class="library-sub">${count} ${t("library.episodes", "ep")} | ${formatSize(size)}</span>
                <button class="icon-btn" data-delete="season" title="${t("common.delete", "Delete")}">&times;</button>
              </div>
            </div>
            <div class="library-children">${rows}</div>
          </div>`;
      })
      .join("");
  }

  /* ===== Expanding ===== */
  const LOADERS = { location: loadTypes, title: loadTitle };

  tree.addEventListener("click", async (event) => {
    if (event.target.closest("[data-delete]")) return;

    const row = event.target.closest("[data-toggle]");
    if (!row) return;

    const node = row.parentElement;
    const children = row.nextElementSibling;
    const arrow = row.querySelector(".arrow");
    const expanding = !children.classList.contains("expanded");

    if (row.dataset.toggle === "type") {
      children.classList.toggle("expanded", expanding);
      arrow.classList.toggle("expanded", expanding);
      return;
    }

    if (expanding && !node.dataset.loaded) {
      const loader = LOADERS[row.dataset.toggle];
      if (loader) {
        node.dataset.loaded = "1";
        await loader(node);
      }
    }

    children.classList.toggle("expanded", expanding);
    arrow.classList.toggle("expanded", expanding);
  });

  /* ===== Deleting ===== */
  function confirmMessage(kind, node) {
    const titleNode = node.closest("[data-folder]");
    const name = titleNode ? titleNode.dataset.folder : "";
    if (kind === "title") {
      return t("library.confirm_title", 'Really delete all of "{name}"?', { name });
    }
    if (kind === "season") {
      const season = node.closest("[data-season]").dataset.season;
      if (season === "movie") {
        return t("library.confirm_movies", 'Really delete all movies of "{name}"?', {
          name
        });
      }
      return t("library.confirm_season", 'Really delete season {season} of "{name}"?', {
        season,
        name
      });
    }
    const row = node.closest("[data-episode]");
    if (row.dataset.movieId) {
      const file = row.querySelector(".library-ep-file").textContent;
      return `${t("library.confirm_movie", "Really delete this movie?")}\n${file}`;
    }
    return t("library.confirm_episode", "Really delete this episode?");
  }

  tree.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-delete]");
    if (!button) return;
    event.stopPropagation();

    const kind = button.dataset.delete;
    const titleNode = button.closest("[data-folder]");
    const locationNode = button.closest("[data-location]");
    const location = locations[Number(locationNode.dataset.location)];

    if (!window.confirm(confirmMessage(kind, button))) return;

    const payload = {
      folder: titleNode.dataset.folder,
      custom_path_id: location.custom_path_id,
      lang_folder: location.lang_folder
    };
    if (kind !== "title") {
      const season = button.closest("[data-season]").dataset.season;
      payload.season = season === "movie" ? season : Number(season);
    }
    if (kind === "episode") {
      const row = button.closest("[data-episode]");
      payload.episode = Number(row.dataset.episode);
      if (payload.season === "movie") payload.movie_id = row.dataset.movieId;
    }

    try {
      await apiSend("/api/library/delete", "POST", payload);
      showToast(t("library.deleted", "Deleted"));
      await load();
    } catch (error) {
      showToast(error.message);
      if (payload.movie_id) await loadTitle(titleNode);
    }
  });

  if (refreshBtn) refreshBtn.addEventListener("click", load);

  /* ===== Completeness check (issue #405) =====
   * Read-only: asks the backend to compare every title against aniworld.to and
   * report what is missing locally. Nothing is ever downloaded here.
   */
  const checkBtn = document.getElementById("libraryCheckBtn");
  const checkPanel = document.getElementById("libraryCheckPanel");
  const checkSummary = document.getElementById("libraryCheckSummary");
  const checkReport = document.getElementById("libraryCheckReport");
  let checkTimer = null;

  const CHECK_STATUS_CLASS = {
    complete: "status-completed",
    incomplete: "status-queued",
    "no-match": "status-cancelled",
    "search-failed": "status-cancelled",
    error: "status-failed",
  };

  function checkStatusLabel(status) {
    const labels = {
      complete: t("library.check_complete", "Complete"),
      incomplete: t("library.check_incomplete", "Incomplete"),
      "no-match": t("library.check_no_match", "Not found online"),
      "search-failed": t("library.check_search_failed", "Search failed"),
      error: t("common.failed", "Failed"),
    };
    return labels[status] || status;
  }

  function checkWaitingNote(row) {
    const parts = [];
    if (row.waiting) {
      parts.push(
        t("library.check_waiting_n", "{n} not out in {lang} yet")
          .replace("{n}", row.waiting)
          .replace("{lang}", esc((row.languages || []).join(", ")))
      );
    }
    if (row.unreleased) {
      parts.push(
        t("library.check_unreleased_n", "{n} not aired yet").replace("{n}", row.unreleased)
      );
    }
    return parts.join(" · ");
  }

  function checkMatchedNote(row) {
    return t("library.check_matched", "compared with: {title}")
      .replace("{title}", () => esc(row.matched_title));
  }

  function checkRowDetail(row) {
    if (row.status === "incomplete") {
      const waiting = checkWaitingNote(row);
      return (
        `${row.have}/${row.online_total} ${t("library.episodes", "ep")} · ` +
        t("library.check_missing_n", "{n} missing").replace("{n}", row.missing) +
        (waiting ? ` · ${waiting}` : "") +
        ` · ${checkMatchedNote(row)}`
      );
    }
    if (row.status === "no-match" || row.status === "search-failed") {
      return `${row.have} ${t("library.episodes", "ep")} ${t("library.check_local_only", "on disk")}`;
    }
    const reason =
      row.reason === "no-episodes"
        ? t("library.check_no_episodes", "No episodes could be read from aniworld.to")
        : esc(row.reason);
    return row.matched_title ? `${reason} · ${checkMatchedNote(row)}` : reason;
  }

  // Only "not found": a failed search is worth seeing, the site may be down
  const UNMATCHED = new Set(["no-match"]);
  const HIDE_KEY = "aniworld.library.hideUnmatched";
  let hideUnmatched = false;
  try {
    hideUnmatched = localStorage.getItem(HIDE_KEY) === "1";
  } catch {
    /* storage blocked: the filter starts off */
  }
  let lastCheckState = null;

  function renderCheckReport(state) {
    lastCheckState = state;
    const report = state.report;

    if (state.running) {
      const p = state.progress || {};
      checkSummary.textContent =
        t("library.check_running", "Checking...") +
        (p.total ? ` ${p.done || 0}/${p.total}` : "");
    } else if (report) {
      checkSummary.textContent = t(
        "library.check_summary",
        "{complete} complete, {incomplete} incomplete, {missing} episode(s) missing, {unmatched} not found"
      )
        .replace("{complete}", report.complete)
        .replace("{incomplete}", report.incomplete)
        .replace("{missing}", report.missing_episodes)
        .replace("{unmatched}", report.unmatched) +
        (report.waiting_episodes
          ? " · " +
            t("library.check_summary_waiting", "{n} waiting for their language").replace(
              "{n}",
              report.waiting_episodes
            )
          : "");
    } else {
      checkSummary.textContent = "";
    }

    if (!report) {
      checkReport.innerHTML = state.running
        ? `<div class="empty-state">${t("library.check_running", "Checking...")}</div>`
        : "";
      return;
    }

    // Only the titles that need attention; complete ones are just counted above.
    const open = (report.results || []).filter((row) => row.status !== "complete");
    const unmatchedCount = open.filter((row) => UNMATCHED.has(row.status)).length;
    const rows = hideUnmatched ? open.filter((row) => !UNMATCHED.has(row.status)) : open;
    const toggle = unmatchedCount
      ? `<button type="button" class="btn btn-ghost check-filter" data-action="toggle-unmatched">${
          hideUnmatched
            ? t("library.show_unmatched", "Show titles not found online ({n})").replace("{n}", unmatchedCount)
            : t("library.hide_unmatched", "Hide titles not found online")
        }</button>`
      : "";
    if (!rows.length) {
      checkReport.innerHTML = `<div class="empty-state">${t("library.check_all_complete", "Every matched title is complete.")}</div>${toggle}`;
      return;
    }

    const stopped = report.stopped && !state.running
      ? `<div class="empty-state">${t("library.check_stopped", "aniworld.to is not reachable. The check was stopped.")}</div>`
      : "";
    checkReport.innerHTML = stopped + rows
      .map((row) => {
        const cls = CHECK_STATUS_CLASS[row.status] || "status-queued";
        const where = row.where
          ? `<span class="sync-row-where">${esc(row.where)}</span>`
          : "";
        return `
          <div class="sync-row">
            <div class="sync-row-main">
              <span class="sync-row-title">${esc(row.folder)}${where}</span>
              <span class="sync-row-detail">${checkRowDetail(row)}</span>
            </div>
            <span class="status-pill ${cls}">${esc(checkStatusLabel(row.status))}</span>
          </div>`;
      })
      .join("") + toggle;
  }

  checkReport?.addEventListener("click", (event) => {
    const el = event.target.closest('[data-action="toggle-unmatched"]');
    if (!el || !lastCheckState) return;
    hideUnmatched = !hideUnmatched;
    try {
      localStorage.setItem(HIDE_KEY, hideUnmatched ? "1" : "0");
    } catch {
      /* remembered for this visit only */
    }
    renderCheckReport(lastCheckState);
  });

  async function pollCheck() {
    let state;
    try {
      state = await apiFetch("/api/library/check/status");
    } catch (error) {
      checkBtn.disabled = false;
      checkBtn.textContent = t("library.check", "Check completeness");
      return;
    }
    if (state.running || state.report) checkPanel.hidden = false;
    renderCheckReport(state);
    checkBtn.disabled = Boolean(state.running);
    checkBtn.textContent = state.running
      ? t("library.check_running", "Checking...")
      : t("library.check", "Check completeness");
    clearTimeout(checkTimer);
    if (state.running) checkTimer = setTimeout(pollCheck, 2000);
  }

  if (checkBtn) {
    checkBtn.addEventListener("click", async () => {
      checkPanel.hidden = false;
      checkBtn.disabled = true;
      checkBtn.textContent = t("library.check_running", "Checking...");
      checkReport.innerHTML = `<div class="empty-state">${t("library.check_running", "Checking...")}</div>`;
      try {
        await apiSend("/api/library/check", "POST");
      } catch (error) {
        // A run may already be going (HTTP 409): the poll below shows it
        showToast(error.message);
      }
      pollCheck();
    });
    pollCheck();
  }

  load();
})();
