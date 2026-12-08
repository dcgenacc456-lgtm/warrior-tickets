(() => {
  "use strict";

  /* ======================================================================
   * Discord text rendering (custom emoji + light markdown)
   * ====================================================================== */

  // Matches <:name:id> and <a:name:id> *after* the text has been HTML-escaped.
  const ESCAPED_CUSTOM_EMOJI = /&lt;(a?):([a-zA-Z0-9_]{2,32}):(\d{15,20})&gt;/g;

  function escapeHtml(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function customEmojiToImg(match, animated, name, id) {
    const ext = animated === "a" ? "gif" : "png";
    const src = `https://cdn.discordapp.com/emojis/${id}.${ext}?size=96&quality=lossless`;
    return `<img class="dc-emoji" src="${src}" alt=":${name}:" title=":${name}:" loading="lazy" onerror="this.replaceWith(document.createTextNode(':${name}:'))">`;
  }

  /** Emoji only — used for emoji slots such as dropdown option icons. */
  function renderEmoji(text) {
    if (text == null || text === "") return "";
    let s = escapeHtml(text);
    s = s.replace(ESCAPED_CUSTOM_EMOJI, customEmojiToImg);
    return s;
  }

  /** Emoji + basic markdown — used for embed titles, descriptions and footers. */
  function renderDiscord(text) {
    if (text == null || text === "") return "";
    let s = escapeHtml(text);
    s = s.replace(ESCAPED_CUSTOM_EMOJI, customEmojiToImg);
    s = s.replace(/`([^`\n]+)`/g, "<code>$1</code>");
    s = s.replace(/\*\*\*([^*\n]+)\*\*\*/g, "<strong><em>$1</em></strong>");
    s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
    s = s.replace(/__([^_\n]+)__/g, "<u>$1</u>");
    s = s.replace(/~~([^~\n]+)~~/g, "<s>$1</s>");
    s = s.replace(/\n/g, "<br>");
    return s;
  }

  function setDC(el, text) {
    if (el) el.innerHTML = renderDiscord(text);
  }

  function setEmoji(el, text) {
    if (el) el.innerHTML = renderEmoji(text);
  }

  const $ = (id) => document.getElementById(id);

  /* Initial render pass: convert server-rendered Discord text so that custom emoji
   * codes render as images instead of showing their raw "<:name:id>" markup.
   * This runs before any reactive preview function touches the DOM. */
  document.querySelectorAll("[data-dc]").forEach((el) => setDC(el, el.textContent));
  document.querySelectorAll("[data-dc-emoji]").forEach((el) => setEmoji(el, el.textContent));

  /* ======================================================================
   * Global progress bar + toasts
   * ====================================================================== */

  const bar = $("global-progress");
  function showBar() { if (bar) bar.classList.add("on"); }
  function hideBar() { if (bar) bar.classList.remove("on"); }

  function showToast(message, type = "ok") {
    let container = $("toast-container");
    if (!container) {
      container = document.createElement("div");
      container.id = "toast-container";
      document.body.appendChild(container);
    }
    const toast = document.createElement("div");
    toast.className = `toast toast-${type}`;
    const ico = document.createElement("span");
    ico.className = "toast-ico";
    ico.textContent = type === "ok" ? "✅" : "⚠️";
    const msg = document.createElement("span");
    // Server messages can contain user-supplied labels — never inject them as HTML.
    msg.textContent = String(message == null ? "" : message);
    toast.appendChild(ico);
    toast.appendChild(msg);
    container.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transform = "translateY(12px)";
      setTimeout(() => toast.remove(), 300);
    }, 4000);
  }

  /* ======================================================================
   * Tab navigation
   * ====================================================================== */

  const navTabs = document.querySelectorAll(".nav-tab");
  const tabContents = document.querySelectorAll(".tab-content");
  const topbarHeading = $("topbar-heading");

  function switchTab(targetId) {
    navTabs.forEach((t) => {
      const match = t.getAttribute("data-tab") === targetId || t.getAttribute("href") === `#${targetId}`;
      t.classList.toggle("active", match);
    });
    let title = "";
    tabContents.forEach((c) => {
      const on = c.id === targetId;
      c.classList.toggle("active", on);
      if (on) title = c.getAttribute("data-title") || "";
    });
    if (topbarHeading && title) topbarHeading.textContent = title;
    if (history.replaceState) history.replaceState(null, null, `#${targetId}`);
    if (targetId === "tab-console") refreshLogs();
  }

  navTabs.forEach((tab) => {
    tab.addEventListener("click", (e) => {
      e.preventDefault();
      const target = tab.getAttribute("data-tab") || (tab.getAttribute("href") || "").replace("#", "");
      if (target) switchTab(target);
    });
  });

  const initialHash = window.location.hash.replace("#", "");
  if (initialHash && document.getElementById(initialHash)) {
    switchTab(initialHash);
  } else if (topbarHeading) {
    const active = document.querySelector(".tab-content.active");
    if (active) topbarHeading.textContent = active.getAttribute("data-title") || topbarHeading.textContent;
  }

  /* ======================================================================
   * Generic AJAX forms
   * ====================================================================== */

  document.querySelectorAll("form[data-ajax='1']").forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      try {
        const fd = new FormData(form);
        const res = await fetch(form.action, { method: "POST", body: fd, credentials: "same-origin" });
        if (!res.ok) throw new Error(String(res.status));
        showToast("Changes saved successfully!", "ok");
        setTimeout(() => window.location.reload(), 450);
      } catch (err) {
        hideBar();
        showToast("Save failed — check your inputs and try again.", "error");
      }
    });
  });

  async function postForm(url, fd) {
    const res = await fetch(url, { method: "POST", body: fd, credentials: "same-origin" });
    let json = null;
    try {
      json = await res.json();
    } catch {
      json = null;
    }
    if (!res.ok || !json || !json.ok) {
      throw new Error((json && json.error) || `Request failed (${res.status})`);
    }
    return json;
  }

  /* ======================================================================
   * Modals
   * ====================================================================== */

  function openModal(id) {
    const el = $(id);
    if (el) el.classList.add("open");
  }
  function closeModal(id) {
    const el = $(id);
    if (el) el.classList.remove("open");
  }

  document.querySelectorAll(".modal-close, [data-modal-close]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const modal = btn.closest(".modal-overlay");
      if (modal) modal.classList.remove("open");
    });
  });

  document.querySelectorAll(".modal-overlay").forEach((overlay) => {
    overlay.addEventListener("click", (e) => {
      if (e.target === overlay) overlay.classList.remove("open");
    });
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    document.querySelectorAll(".modal-overlay.open").forEach((m) => m.classList.remove("open"));
  });

  /* ======================================================================
   * Dropdown Manager GUI
   * ====================================================================== */

  const btnAddOption = $("btn-add-dropdown-option");
  if (btnAddOption) {
    btnAddOption.addEventListener("click", () => {
      $("form-dropdown-option").reset();
      $("modal-dropdown-title").textContent = "Add Dropdown Option";
      $("dropdown-option-id").removeAttribute("readonly");
      $("dropdown-option-action").value = "add";
      setEmoji($("dropdown-emoji-preview"), "");
      openModal("modal-dropdown-option");
    });
  }

  document.querySelectorAll(".btn-edit-option").forEach((btn) => {
    btn.addEventListener("click", () => {
      let data = {};
      try {
        data = JSON.parse(btn.getAttribute("data-option") || "{}");
      } catch {
        data = {};
      }
      $("modal-dropdown-title").textContent = "Edit Dropdown Option";
      $("dropdown-option-id").value = data.id || "";
      $("dropdown-option-id").setAttribute("readonly", "1");
      $("dropdown-option-label").value = data.label || "";
      $("dropdown-option-desc").value = data.description || "";
      $("dropdown-option-emoji").value = data.emoji || "";
      $("dropdown-option-cat").value = data.category_id || "";
      $("dropdown-option-action").value = "edit";
      setEmoji($("dropdown-emoji-preview"), data.emoji || "");
      openModal("modal-dropdown-option");
    });
  });

  const emojiFieldPreview = (inputId, previewId) => {
    const inp = $(inputId);
    const prev = $(previewId);
    if (!inp || !prev) return;
    inp.addEventListener("input", () => setEmoji(prev, inp.value.trim()));
  };
  emojiFieldPreview("dropdown-option-emoji", "dropdown-emoji-preview");
  emojiFieldPreview("btn-editor-emoji", "btn-emoji-preview");

  const formDropdownOpt = $("form-dropdown-option");
  if (formDropdownOpt) {
    formDropdownOpt.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      const action = $("dropdown-option-action").value;
      const url = action === "edit" ? "/api/dropdown/option/edit" : "/api/dropdown/option/add";
      try {
        const json = await postForm(url, new FormData(formDropdownOpt));
        showToast(json.message, "ok");
        setTimeout(() => window.location.reload(), 450);
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  document.querySelectorAll(".btn-toggle-option").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-id");
      showBar();
      const fd = new FormData();
      fd.append("id", id);
      try {
        await postForm("/api/dropdown/option/toggle-pause", fd);
        showToast("Option status toggled", "ok");
        setTimeout(() => window.location.reload(), 350);
      } catch {
        hideBar();
        showToast("Could not toggle option", "error");
      }
    });
  });

  document.querySelectorAll(".btn-delete-option").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-id");
      if (!confirm(`Are you sure you want to delete dropdown option '${id}'?`)) return;
      showBar();
      const fd = new FormData();
      fd.append("id", id);
      try {
        const json = await postForm("/api/dropdown/option/delete", fd);
        showToast(json.message, "ok");
        setTimeout(() => window.location.reload(), 350);
      } catch {
        hideBar();
        showToast("Could not delete option", "error");
      }
    });
  });

  /* ======================================================================
   * Button Manager GUI
   * ====================================================================== */

  const btnAddBtn = $("btn-add-panel-button");
  if (btnAddBtn) {
    btnAddBtn.addEventListener("click", () => {
      $("form-button-editor").reset();
      $("modal-button-title").textContent = "Add Panel Button";
      $("btn-editor-id").removeAttribute("readonly");
      $("btn-editor-action").value = "add";
      setEmoji($("btn-emoji-preview"), "");
      openModal("modal-button-editor");
    });
  }

  document.querySelectorAll(".btn-edit-button").forEach((btn) => {
    btn.addEventListener("click", () => {
      let data = {};
      try {
        data = JSON.parse(btn.getAttribute("data-button") || "{}");
      } catch {
        data = {};
      }
      $("modal-button-title").textContent = "Edit Panel Button";
      $("btn-editor-id").value = data.id || "";
      $("btn-editor-id").setAttribute("readonly", "1");
      $("btn-editor-label").value = data.label || "";
      $("btn-editor-emoji").value = data.emoji || "";
      $("btn-editor-style").value = data.style || "primary";
      $("btn-editor-type").value = data.type_id || data.id || "";
      $("btn-editor-cat").value = data.category_id || "";
      $("btn-editor-row").value = data.row_idx !== undefined ? data.row_idx : 0;
      $("btn-editor-action").value = "edit";
      setEmoji($("btn-emoji-preview"), data.emoji || "");
      openModal("modal-button-editor");
    });
  });

  const formButtonEdit = $("form-button-editor");
  if (formButtonEdit) {
    formButtonEdit.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      const action = $("btn-editor-action").value;
      const url = action === "edit" ? "/api/button/edit" : "/api/button/add";
      try {
        const json = await postForm(url, new FormData(formButtonEdit));
        showToast(json.message, "ok");
        setTimeout(() => window.location.reload(), 450);
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  document.querySelectorAll(".btn-toggle-button").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-id");
      showBar();
      const fd = new FormData();
      fd.append("id", id);
      try {
        await postForm("/api/button/toggle-pause", fd);
        showToast("Button status toggled", "ok");
        setTimeout(() => window.location.reload(), 350);
      } catch {
        hideBar();
        showToast("Could not toggle button", "error");
      }
    });
  });

  document.querySelectorAll(".btn-delete-button").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-id");
      if (!confirm(`Are you sure you want to delete button '${id}'?`)) return;
      showBar();
      const fd = new FormData();
      fd.append("id", id);
      try {
        const json = await postForm("/api/button/delete", fd);
        showToast(json.message, "ok");
        setTimeout(() => window.location.reload(), 350);
      } catch {
        hideBar();
        showToast("Could not delete button", "error");
      }
    });
  });

  /* ======================================================================
   * Category Welcome Embeds
   * ====================================================================== */

  const catSelector = $("welcome-category-select");
  const formWelcome = $("form-category-welcome");
  let catWelcomesData = {};
  try {
    const raw = $("raw-cat-welcomes-json");
    if (raw) catWelcomesData = JSON.parse(raw.textContent || "{}");
  } catch {
    catWelcomesData = {};
  }

  function currentCategoryLabel() {
    if (!catSelector) return "General Support";
    const opt = catSelector.options[catSelector.selectedIndex];
    return opt ? opt.textContent.replace(/\s*\(.*\)\s*$/, "") : "General Support";
  }

  function substituteWelcomePlaceholders(text) {
    return String(text || "")
      .replace(/\{user_mention\}/g, "@Member")
      .replace(/\{user_name\}/g, "Member")
      .replace(/\{user_id\}/g, "123456789012345678")
      .replace(/\{ticket_name\}/g, "ticket-101")
      .replace(/\{channel_name\}/g, "ticket-101")
      .replace(/\{category_name\}/g, currentCategoryLabel())
      .replace(/\{type_id\}/g, catSelector ? catSelector.value : "support")
      .replace(/\{ticket_id\}/g, "101");
  }

  function updateWelcomePreview() {
    const title = $("w-input-title")?.value || "Ticket opened";
    const desc = $("w-input-desc")?.value || "Describe your issue; staff will assist shortly.";
    const color = $("w-input-color")?.value || "12852794";
    const an = $("w-input-author-name")?.value || "";
    const ai = $("w-input-author-icon")?.value || "";
    const fn = $("w-input-footer-text")?.value || "Warrior Ticket System";
    const fi = $("w-input-footer-icon")?.value || "";
    const th = $("w-input-thumb")?.value || "";
    const im = $("w-input-image")?.value || "";

    const previewEmbed = $("welcome-embed-preview");
    if (!previewEmbed) return;

    let hexColor = "#C41E3A";
    const cInt = parseInt(color, 10);
    if (!Number.isNaN(cInt)) hexColor = "#" + cInt.toString(16).padStart(6, "0").slice(-6);
    previewEmbed.style.borderLeftColor = hexColor;

    setDC($("wp-title"), substituteWelcomePlaceholders(title));
    setDC($("wp-desc"), substituteWelcomePlaceholders(desc));
    setDC($("wp-footer"), fn);
    setDC($("wp-type"), catSelector ? catSelector.value : "support");

    const authorWrap = $("wp-author");
    if (authorWrap) {
      authorWrap.style.display = an ? "flex" : "none";
      setDC($("wp-author-name"), an);
      const icon = $("wp-author-icon");
      if (icon) {
        icon.style.display = ai ? "inline-block" : "none";
        if (ai) icon.src = ai;
      }
    }

    const footerIcon = $("wp-footer-icon");
    if (footerIcon) {
      footerIcon.style.display = fi ? "inline-block" : "none";
      if (fi) footerIcon.src = fi;
    }

    const elThumb = $("wp-thumb");
    if (elThumb) {
      elThumb.style.display = th ? "block" : "none";
      if (th) elThumb.src = th;
    }
    const elImage = $("wp-image");
    if (elImage) {
      elImage.style.display = im ? "block" : "none";
      if (im) elImage.src = im;
    }
  }

  function loadCategoryWelcomeData(typeId) {
    const data = catWelcomesData[typeId] || {};
    $("w-input-type-id").value = typeId;
    $("w-input-title").value = data.title || "";
    $("w-input-desc").value = data.description || "";
    $("w-input-color").value = data.color || "12852794";
    $("w-input-author-name").value = data.author_name || "";
    $("w-input-author-icon").value = data.author_icon_url || "";
    $("w-input-footer-text").value = data.footer_text || "";
    $("w-input-footer-icon").value = data.footer_icon_url || "";
    $("w-input-thumb").value = data.thumbnail_url || "";
    $("w-input-image").value = data.image_url || "";
    $("w-input-roles").value = (data.mention_roles || []).join(" ");
    $("w-input-fields").value = data.fields ? JSON.stringify(data.fields, null, 2) : "";

    const badge = $("welcome-status-badge");
    if (badge) {
      badge.textContent = catWelcomesData[typeId] ? "Customized" : "Inherits Global";
      badge.className = `pill ${catWelcomesData[typeId] ? "ok" : "warn"}`;
    }
    updateWelcomePreview();
  }

  if (catSelector) {
    catSelector.addEventListener("change", () => loadCategoryWelcomeData(catSelector.value));
    if (catSelector.value) loadCategoryWelcomeData(catSelector.value);
  }

  document
    .querySelectorAll("#form-category-welcome input, #form-category-welcome textarea")
    .forEach((i) => i.addEventListener("input", updateWelcomePreview));

  if (formWelcome) {
    formWelcome.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      try {
        const json = await postForm("/api/category-welcome/save", new FormData(formWelcome));
        showToast(json.message, "ok");
        setTimeout(() => window.location.reload(), 450);
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });

    const btnResetCat = $("btn-reset-category-welcome");
    if (btnResetCat) {
      btnResetCat.addEventListener("click", async () => {
        const typeId = $("w-input-type-id").value;
        if (!typeId) return;
        if (!confirm(`Revert welcome settings for '${typeId}' to global defaults?`)) return;
        showBar();
        const fd = new FormData();
        fd.append("type_id", typeId);
        try {
          const json = await postForm("/api/category-welcome/delete", fd);
          showToast(json.message, "ok");
          setTimeout(() => window.location.reload(), 350);
        } catch {
          hideBar();
          showToast("Error resetting category", "error");
        }
      });
    }
  }

  /* ======================================================================
   * Per-Member Ticket Limit Lookup & Reset
   * ====================================================================== */

  const btnLookupLimit = $("btn-lookup-limit");
  const memberSearchInput = $("member-limit-search-id");
  const memberResultCard = $("member-limit-result");

  if (btnLookupLimit && memberSearchInput) {
    btnLookupLimit.addEventListener("click", async () => {
      const uid = memberSearchInput.value.trim();
      if (!uid) {
        showToast("Please enter a Discord User ID", "error");
        return;
      }
      showBar();
      try {
        const res = await fetch(`/api/member-limit?user_id=${encodeURIComponent(uid)}`, {
          credentials: "same-origin",
        });
        const json = await res.json();
        hideBar();
        if (!res.ok || !json.ok) throw new Error(json.error || "Member lookup failed");
        const u = json.usage || {};
        memberResultCard.style.display = "block";
        $("mlr-user-id").textContent = u.user_id != null ? `· ${u.user_id}` : "";
        $("mlr-total-open").textContent = u.total_open;
        $("mlr-active-counted").textContent = u.active_counted;
        $("mlr-exempt-count").textContent = u.exempt_count;
        $("mlr-max-limit").textContent = u.max_limit;
        $("mlr-remaining").textContent = u.remaining;

        const lastReset = u.last_reset;
        const resetDesc = lastReset
          ? `Reset on ${String(lastReset.reset_at || "").slice(0, 19).replace("T", " ")} by ${lastReset.admin_id}`
          : "Never reset";
        $("mlr-last-reset").textContent = resetDesc;
        $("btn-execute-reset-limit").setAttribute("data-user-id", u.user_id);
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  const btnExecResetLimit = $("btn-execute-reset-limit");
  if (btnExecResetLimit) {
    btnExecResetLimit.addEventListener("click", async () => {
      const uid = btnExecResetLimit.getAttribute("data-user-id");
      if (!uid) return;
      if (
        !confirm(
          `Reset ticket opening limit for User ID ${uid}?\n\nTheir existing open tickets will remain unaffected and will be exempted from their limit counter.`
        )
      ) {
        return;
      }
      showBar();
      const fd = new FormData();
      fd.append("user_id", uid);
      try {
        const json = await postForm("/api/member-limit/reset", fd);
        showToast(json.message, "ok");
        if (btnLookupLimit) btnLookupLimit.click();
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  /* ======================================================================
   * Inactivity Alert DM Preview
   * ====================================================================== */

  const inactMsgInput = $("inactivity-msg-input");
  const inactPreviewText = $("inactivity-preview-text");
  if (inactMsgInput && inactPreviewText) {
    inactMsgInput.addEventListener("input", () => {
      let t = inactMsgInput.value || "Hello User, your ticket #ticket-1 has been inactive for a while.";
      t = t
        .replace("{user_name}", "WarriorMember")
        .replace("{ticket_channel}", "#ticket-101-support")
        .replace("{ticket_name}", "ticket-101-support")
        .replace("{category_name}", "General Support");
      setDC(inactPreviewText, t);
    });
  }

  /* ======================================================================
   * Shared colour helpers + image/author binder
   * ====================================================================== */

  function bindColorPair(pickerId, decId, cardEl) {
    const picker = $(pickerId);
    const dec = $(decId);
    if (!picker || !dec) return;

    const applyHex = (hex) => {
      picker.value = hex;
      if (cardEl) cardEl.style.borderLeftColor = hex;
    };

    picker.addEventListener("input", () => {
      const hex = picker.value;
      const value = parseInt(hex.replace("#", ""), 16);
      dec.value = Number.isNaN(value) ? 0 : value;
      applyHex(hex);
    });

    dec.addEventListener("input", () => {
      const value = parseInt(dec.value, 10);
      if (!Number.isNaN(value)) {
        const hex = "#" + value.toString(16).padStart(6, "0").slice(-6);
        applyHex(hex);
      }
    });

    // Initialise the picker from the stored decimal value.
    const initial = parseInt(dec.value, 10);
    if (!Number.isNaN(initial)) {
      applyHex("#" + initial.toString(16).padStart(6, "0").slice(-6));
    }
  }

  function bindImage(inputId, imgId) {
    const inp = $(inputId);
    const img = $(imgId);
    if (!inp || !img) return;
    const sync = () => {
      const v = inp.value.trim();
      img.style.display = v ? "block" : "none";
      if (v) img.src = v;
    };
    inp.addEventListener("input", sync);
    sync();
  }

  function bindAuthor(nameId, iconId, wrapId, nameOutId, iconOutId) {
    const nameInp = $(nameId);
    const iconInp = $(iconId);
    const wrap = $(wrapId);
    if (!wrap) return;
    const sync = () => {
      const n = nameInp ? nameInp.value : "";
      wrap.style.display = n ? "flex" : "none";
      setDC($(nameOutId), n);
      const icon = $(iconOutId);
      if (icon) {
        const v = iconInp ? iconInp.value.trim() : "";
        icon.style.display = v ? "inline-block" : "none";
        if (v) icon.src = v;
      }
    };
    if (nameInp) nameInp.addEventListener("input", sync);
    if (iconInp) iconInp.addEventListener("input", sync);
    sync();
  }

  function bindFooterIcon(inputId, imgId) {
    const inp = $(inputId);
    const img = $(imgId);
    if (!inp || !img) return;
    const sync = () => {
      const v = inp.value.trim();
      img.style.display = v ? "inline-block" : "none";
      if (v) img.src = v;
    };
    inp.addEventListener("input", sync);
    sync();
  }

  /* ======================================================================
   * Ticket Embed Panel Editor & Interactive Dropdown Menu
   * ====================================================================== */

  const peTitle = $("pe-title");
  const peDesc = $("pe-desc");
  const peFooter = $("pe-footer");
  const prevEmbed = $("discord-panel-embed-card");

  function updatePanelPreview() {
    setDC($("prev-pe-title"), peTitle ? peTitle.value || "Create a Support Ticket" : "");
    setDC($("prev-pe-desc"), peDesc ? peDesc.value || "" : "");
    setDC($("prev-pe-footer"), peFooter ? peFooter.value || "Warrior Ticket System" : "");
  }

  bindColorPair("pe-color-picker", "pe-color-dec", prevEmbed);
  bindAuthor("pe-author-name", "pe-author-icon", "prev-pe-author-wrap", "prev-pe-author-name", "prev-pe-author-icon");
  bindImage("pe-thumb", "prev-pe-thumb");
  bindImage("pe-image", "prev-pe-image");
  [peTitle, peDesc, peFooter].forEach((input) => {
    if (input) input.addEventListener("input", updatePanelPreview);
  });

  // Interactive simulated dropdown in the panel preview.
  const dropTrigger = $("interactive-dropdown-trigger");
  const dropMenu = $("interactive-dropdown-menu");
  const dropArrow = $("prev-dropdown-arrow");
  const dropPh = $("prev-dropdown-ph");

  function closeDropMenu() {
    if (dropMenu) dropMenu.classList.remove("open");
    if (dropArrow) dropArrow.style.transform = "rotate(0deg)";
  }

  if (dropTrigger && dropMenu) {
    dropTrigger.addEventListener("click", (e) => {
      e.stopPropagation();
      const isOpen = dropMenu.classList.contains("open");
      if (isOpen) {
        closeDropMenu();
      } else {
        dropMenu.classList.add("open");
        if (dropArrow) dropArrow.style.transform = "rotate(180deg)";
      }
    });

    document.querySelectorAll(".interactive-option-row").forEach((row) => {
      row.addEventListener("click", (e) => {
        e.stopPropagation();
        const labelEl = row.querySelector(".dc-option-label");
        const label = labelEl ? labelEl.textContent.trim() : "Option Selected";
        const emojiEl = row.querySelector(".dc-option-emoji");
        if (dropPh && emojiEl) {
          dropPh.innerHTML = "";
          const clone = emojiEl.cloneNode(true);
          dropPh.appendChild(clone);
          const text = document.createElement("span");
          text.style.cssText = "color:#fff;font-weight:600;margin-left:6px;";
          text.textContent = label;
          dropPh.appendChild(text);
        }
        closeDropMenu();
        showToast(`Selected option: ${label} (interactive preview)`, "ok");
      });
    });

    document.addEventListener("click", (e) => {
      if (
        dropMenu.classList.contains("open") &&
        !dropTrigger.contains(e.target) &&
        !dropMenu.contains(e.target)
      ) {
        closeDropMenu();
      }
    });
  }

  const formPanelEmbed = $("form-panel-embed-editor");
  if (formPanelEmbed) {
    formPanelEmbed.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      try {
        const json = await postForm("/api/panel/save-embed", new FormData(formPanelEmbed));
        hideBar();
        showToast(json.message || "Ticket Panel Embed saved successfully!", "ok");
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  const btnPostDirect = $("btn-post-panel-direct");
  if (btnPostDirect) {
    btnPostDirect.addEventListener("click", async () => {
      const chInput = $("pe-channel-id");
      const cid = chInput ? chInput.value.trim() : "";
      if (!cid) {
        showToast("Please enter a Discord Channel ID first", "error");
        if (chInput) chInput.focus();
        return;
      }
      if (!confirm(`Publish ticket panel embed directly to channel ID ${cid}?`)) return;
      showBar();
      const fd = new FormData();
      fd.append("channel_id", cid);
      try {
        const json = await postForm("/api/panel/post-now", fd);
        hideBar();
        showToast(json.message || "Ticket panel published to Discord!", "ok");
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  /* ======================================================================
   * In-Channel Closed Embed Editor
   * ====================================================================== */

  const ceTitle = $("ce-title");
  const ceDesc = $("ce-desc");
  const ceFooter = $("ce-footer");
  const ceDelay = $("ce-delay");

  function updateClosedPreview() {
    setDC($("prev-ce-title"), ceTitle ? ceTitle.value || "🔒 Ticket Closed" : "");
    if (ceDesc) {
      let d = ceDesc.value || "";
      d = d
        .replace(/\{ticket_name\}/g, "ticket-101")
        .replace(/\{channel_name\}/g, "ticket-101")
        .replace(/\{closed_by\}/g, "StaffMember")
        .replace(/\{reason\}/g, "Issue resolved")
        .replace(/\{duration\}/g, "15m 30s")
        .replace(/\{user_mention\}/g, "@Member");
      setDC($("prev-ce-desc"), d);
    }
    setDC($("prev-ce-footer"), ceFooter ? ceFooter.value || "Ticket closed & archived" : "");
    const delayEl = $("prev-ce-delay-text");
    if (delayEl && ceDelay) delayEl.textContent = ceDelay.value || "5";
  }

  bindColorPair("ce-color-picker", "ce-color-dec", $("prev-closed-embed-card"));
  bindAuthor("ce-author-name", "ce-author-icon", "prev-ce-author-wrap", "prev-ce-author-name", "prev-ce-author-icon");
  bindImage("ce-thumb", "prev-ce-thumb");
  bindImage("ce-image", "prev-ce-image");
  bindFooterIcon("ce-footer-icon", "prev-ce-footer-icon");
  [ceTitle, ceDesc, ceFooter, ceDelay].forEach((inp) => {
    if (inp) inp.addEventListener("input", updateClosedPreview);
  });

  const formClosedEmbed = $("form-closed-embed-editor");
  if (formClosedEmbed) {
    formClosedEmbed.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      try {
        const json = await postForm("/api/closed-embed/save", new FormData(formClosedEmbed));
        hideBar();
        showToast(json.message || "Ticket Closed Embed saved successfully!", "ok");
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  /* ======================================================================
   * Ticket Closed DM Embed Editor
   * ====================================================================== */

  const cdmTitle = $("cdm-title");
  const cdmDesc = $("cdm-desc");
  const cdmFooter = $("cdm-footer");

  function updateCdmPreview() {
    setDC($("prev-cdm-title"), cdmTitle ? cdmTitle.value || "🔒 Your Ticket Has Been Closed" : "");
    if (cdmDesc) {
      let d = cdmDesc.value || "";
      d = d
        .replace(/\{ticket_name\}/g, "ticket-101")
        .replace(/\{channel_name\}/g, "ticket-101")
        .replace(/\{closed_by\}/g, "StaffMember")
        .replace(/\{reason\}/g, "Issue resolved")
        .replace(/\{duration\}/g, "15m 30s")
        .replace(/\{category\}/g, "General Support")
        .replace(/\{user_mention\}/g, "@Member")
        .replace(/\{user_name\}/g, "WarriorMember")
        .replace(/\{user_id\}/g, "123456789012345678");
      setDC($("prev-cdm-desc"), d);
    }
    setDC($("prev-cdm-footer"), cdmFooter ? cdmFooter.value || "Warrior Support • Ticket Closed" : "");
  }

  bindColorPair("cdm-color-picker", "cdm-color-dec", $("prev-cdm-card"));
  bindAuthor("cdm-author-name", "cdm-author-icon", "prev-cdm-author-wrap", "prev-cdm-author-name", "prev-cdm-author-icon");
  bindImage("cdm-thumb", "prev-cdm-thumb");
  bindImage("cdm-image", "prev-cdm-image");
  bindFooterIcon("cdm-footer-icon", "prev-cdm-footer-icon");
  [cdmTitle, cdmDesc, cdmFooter].forEach((inp) => {
    if (inp) inp.addEventListener("input", updateCdmPreview);
  });

  const formCdm = $("form-closed-dm-editor");
  if (formCdm) {
    formCdm.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      try {
        const json = await postForm("/api/settings/closed-dm", new FormData(formCdm));
        hideBar();
        showToast(json.message || "Closed DM Embed settings saved successfully!", "ok");
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  /* ======================================================================
   * Transcript DM Embed Editor
   * ====================================================================== */

  const tdmTitle = $("tdm-title");
  const tdmDesc = $("tdm-desc");
  const tdmFooter = $("tdm-footer");

  function updateTdmPreview() {
    setDC($("prev-tdm-title"), tdmTitle ? tdmTitle.value || "📄 Ticket Conversation Transcript" : "");
    if (tdmDesc) {
      let d = tdmDesc.value || "";
      d = d
        .replace(/\{ticket_name\}/g, "ticket-101")
        .replace(/\{channel_name\}/g, "ticket-101")
        .replace(/\{category\}/g, "General Support")
        .replace(/\{status\}/g, "Closed / Archived")
        .replace(/\{requested_by\}/g, "StaffMember")
        .replace(/\{total_messages\}/g, "14")
        .replace(/\{user_mention\}/g, "@Member")
        .replace(/\{user_id\}/g, "123456789012345678");
      setDC($("prev-tdm-desc"), d);
    }
    setDC($("prev-tdm-footer"), tdmFooter ? tdmFooter.value || "Warrior Ticket Archives" : "");
  }

  bindColorPair("tdm-color-picker", "tdm-color-dec", $("prev-tdm-card"));
  bindAuthor("tdm-author-name", "tdm-author-icon", "prev-tdm-author-wrap", "prev-tdm-author-name", "prev-tdm-author-icon");
  bindImage("tdm-thumb", "prev-tdm-thumb");
  bindImage("tdm-image", "prev-tdm-image");
  bindFooterIcon("tdm-footer-icon", "prev-tdm-footer-icon");
  [tdmTitle, tdmDesc, tdmFooter].forEach((inp) => {
    if (inp) inp.addEventListener("input", updateTdmPreview);
  });

  const formTdm = $("form-transcript-dm-editor");
  if (formTdm) {
    formTdm.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      try {
        const json = await postForm("/api/settings/transcript-dm", new FormData(formTdm));
        hideBar();
        showToast(json.message || "Transcript DM Embed settings saved successfully!", "ok");
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  /* ======================================================================
   * Settings Tab: Bot Presence, Voice AFK, Theme, Password, Logo
   * ====================================================================== */

  // Mobile / VR are platform presets on top of an "online" status.
  const PLATFORM_STATUSES = new Set(["mobile", "vr"]);

  function statusTone(status) {
    if (status === "online" || PLATFORM_STATUSES.has(status)) return "ok";
    if (status === "dnd") return "danger";
    if (status === "invisible") return "secondary";
    return "warn";
  }

  function dotClass(status) {
    return PLATFORM_STATUSES.has(status) ? "online" : status;
  }

  const presenceTypeSelect = $("presence-type-select");
  const streamingWrap = $("streaming-url-wrap");
  if (presenceTypeSelect && streamingWrap) {
    presenceTypeSelect.addEventListener("change", () => {
      streamingWrap.style.display = presenceTypeSelect.value === "streaming" ? "block" : "none";
    });
  }

  const formPresence = $("form-bot-presence");
  if (formPresence) {
    formPresence.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      try {
        const json = await postForm("/api/settings/presence", new FormData(formPresence));
        hideBar();
        showToast(json.message || "Bot presence updated on Discord!", "ok");

        const statusVal = formPresence.querySelector("select[name='status']")?.value || "online";
        const textVal = formPresence.querySelector("input[name='activity_name']")?.value;
        const badge = $("bot-status-badge");
        if (badge) {
          badge.textContent = `Status: ${statusVal.toUpperCase()}`;
          badge.className = `pill ${statusTone(statusVal)}`;
        }
        const dot = $("bot-status-dot");
        if (dot) dot.className = `bot-status-dot ${dotClass(statusVal)}`;
        const actBadge = $("bot-activity-badge");
        if (actBadge && textVal) actBadge.textContent = `Activity: ${textVal}`;
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  const formVoiceAfk = $("form-voice-afk");
  if (formVoiceAfk) {
    formVoiceAfk.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      try {
        const json = await postForm("/api/settings/voice-afk", new FormData(formVoiceAfk));
        hideBar();
        showToast(json.message || "Voice AFK settings applied successfully!", "ok");
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  const formPassword = $("form-change-password");
  if (formPassword) {
    formPassword.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      try {
        const json = await postForm("/api/settings/password", new FormData(formPassword));
        hideBar();
        showToast(json.message || "Password updated successfully!", "ok");
        formPassword.reset();
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  const formTheme = $("form-change-theme");
  const themePicker = $("theme-color-picker");
  const themeHexInput = $("theme-color-hex");

  function applyThemeColor(hex) {
    const root = document.documentElement;
    root.style.setProperty("--theme-accent", hex);
    root.style.setProperty("--theme-glow", hex + "55");
    root.style.setProperty("--red", hex);
    root.style.setProperty("--accent", hex);
    root.style.setProperty("--red-glow", hex + "55");
  }

  if (themePicker && themeHexInput) {
    themePicker.addEventListener("input", () => {
      themeHexInput.value = themePicker.value;
      applyThemeColor(themePicker.value);
    });
    themeHexInput.addEventListener("input", () => {
      if (/^#[0-9A-Fa-f]{6}$/.test(themeHexInput.value)) {
        themePicker.value = themeHexInput.value;
        applyThemeColor(themeHexInput.value);
      }
    });
  }

  if (formTheme) {
    formTheme.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      try {
        const json = await postForm("/api/settings/theme", new FormData(formTheme));
        hideBar();
        showToast(json.message || "Theme color saved!", "ok");
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  const formLogo = $("form-upload-logo");
  if (formLogo) {
    formLogo.addEventListener("submit", async (e) => {
      e.preventDefault();
      showBar();
      try {
        const json = await postForm("/api/settings/upload-logo", new FormData(formLogo));
        hideBar();
        showToast(json.message || "Custom logo updated! Refreshing...", "ok");
        const t = Date.now();
        document.querySelectorAll("img[src*='/assets/logo.png']").forEach((img) => {
          img.src = `/assets/logo.png?v=${t}`;
        });
        setTimeout(() => window.location.reload(), 800);
      } catch (err) {
        hideBar();
        showToast(err.message, "error");
      }
    });
  }

  /* ======================================================================
   * Console & Logs
   * ====================================================================== */

  const logBox = $("console-out");
  const logSearchInput = $("log-search");
  const logLevelFilter = $("log-level-filter");
  let cachedLogs = [];
  let isFetchingLogs = false;

  function renderLogs() {
    if (!logBox) return;
    const search = (logSearchInput?.value || "").toLowerCase();
    const lvl = (logLevelFilter?.value || "ALL").toUpperCase();

    const filtered = cachedLogs.filter((l) => {
      if (lvl !== "ALL" && (l.level || "").toUpperCase() !== lvl) return false;
      if (search) {
        const msg = String(l.message || "").toLowerCase();
        const logger = String(l.logger || "").toLowerCase();
        if (!msg.includes(search) && !logger.includes(search)) return false;
      }
      return true;
    });

    const lines = filtered
      .map((l) => {
        const ts = l.ts ? String(l.ts).slice(0, 19).replace("T", " ") : "";
        const level = String(l.level || "").padEnd(5);
        return `[${ts}] ${level} ${l.logger}: ${l.message}`;
      })
      .join("\n");
    logBox.textContent = lines || "No logs matching current filter.";
    logBox.scrollTop = logBox.scrollHeight;
  }

  async function refreshLogs() {
    if (!logBox || isFetchingLogs) return;
    // Only fetch logs when the console tab is visible; avoids needless load.
    const consoleTab = $("tab-console");
    if (!consoleTab || !consoleTab.classList.contains("active") || document.hidden) return;
    isFetchingLogs = true;
    try {
      const r = await fetch("/api/logs?limit=300", { credentials: "same-origin" });
      const j = await r.json();
      cachedLogs = j.logs || [];
      renderLogs();
    } catch {
      logBox.textContent = "Could not load logs.";
    } finally {
      isFetchingLogs = false;
    }
  }

  if (logSearchInput) logSearchInput.addEventListener("input", renderLogs);
  if (logLevelFilter) logLevelFilter.addEventListener("change", renderLogs);
  setInterval(refreshLogs, 5000);

  /* ======================================================================
   * Live snapshot
   * ====================================================================== */

  const snap = $("live-snapshot");

  async function refreshSnap() {
    if (!snap || document.hidden) return;
    try {
      const r = await fetch("/api/summary", { credentials: "same-origin" });
      const j = await r.json();
      const s = j.snapshot || {};
      const cell = (value, label) =>
        `<div class="stat mini"><b>${escapeHtml(value)}</b><span class="muted">${label}</span></div>`;
      snap.innerHTML =
        cell(s.latency_ms ?? "—", "Latency (ms)") +
        cell(s.guild_member_count ?? "—", "Guild Members") +
        cell(j.open ?? "—", "Synced Tickets") +
        cell((j.counts && j.counts.logs) ?? "—", "Log Entries");

      // Keep the bot profile card fresh too.
      const bu = s.bot_user || {};
      if (bu.id) {
        const idEl = $("bot-id-display");
        if (idEl) idEl.textContent = bu.id;
        const nameEl = $("bot-name-display");
        if (nameEl && bu.name) nameEl.textContent = bu.name;
        const avatarEl = $("bot-avatar-display");
        if (avatarEl && bu.avatar_url) avatarEl.src = bu.avatar_url;
        const latEl = $("bot-latency-display");
        if (latEl) latEl.textContent = `${s.latency_ms ?? "—"} ms`;
        const statusBadge = $("bot-status-badge");
        if (statusBadge && bu.status) {
          const plat = bu.platform ? ` · ${bu.platform.toUpperCase()}` : "";
          statusBadge.textContent = `Status: ${String(bu.status).toUpperCase()}${plat}`;
          statusBadge.className = `pill ${statusTone(bu.platform || bu.status)}`;
        }
        const dot = $("bot-status-dot");
        if (dot && bu.status) dot.className = `bot-status-dot ${dotClass(bu.platform || bu.status)}`;
        if (bu.activity) {
          const actBadge = $("bot-activity-badge");
          if (actBadge) actBadge.textContent = `Activity: ${bu.activity}`;
        }
      }
    } catch {
      /* keep the last known values rather than blanking the panel */
    }
  }

  if (snap) {
    refreshSnap();
    setInterval(refreshSnap, 10000);
  }

  /* ======================================================================
   * Re-run the reactive previews so inputs and previews agree on first paint.
   * ====================================================================== */

  updatePanelPreview();
  updateClosedPreview();
  updateCdmPreview();
  updateTdmPreview();
  updateWelcomePreview();
})();
