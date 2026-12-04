document.addEventListener("DOMContentLoaded", () => {
  const cards = Array.from(document.querySelectorAll("#spotlightFaqAccordion .faq-card"));
  const tabs = Array.from(document.querySelectorAll(".faq-tab"));
  const searchInput = document.getElementById("faqSearchInput");
  const clearSearchBtn = document.getElementById("faqClearSearch");
  const resetFiltersBtn = document.getElementById("faqResetFiltersBtn");
  const expandAllBtn = document.getElementById("faqExpandAllBtn");
  const resultCount = document.getElementById("faqResultCount");
  const emptyState = document.getElementById("faqEmptyState");

  let activeCategory = "all";
  let searchQuery = "";

  function setCardOpen(card, open) {
    const trigger = card.querySelector(".faq-trigger");
    const panel = card.querySelector(".faq-panel");
    card.classList.toggle("is-open", open);
    trigger.setAttribute("aria-expanded", open ? "true" : "false");
    panel.style.maxHeight = open ? `${panel.scrollHeight}px` : "0px";
  }

  // Accordion click behavior
  cards.forEach((card) => {
    const trigger = card.querySelector(".faq-trigger");
    trigger.addEventListener("click", () => {
      const willOpen = !card.classList.contains("is-open");
      setCardOpen(card, willOpen);
      updateExpandAllLabel();
    });
  });

  function updateExpandAllLabel() {
    const visibleCards = cards.filter((c) => c.style.display !== "none");
    if (!visibleCards.length) return;
    const allOpen = visibleCards.every((c) => c.classList.contains("is-open"));
    expandAllBtn.textContent = allOpen ? "Collapse All" : "Expand All";
  }

  expandAllBtn.addEventListener("click", () => {
    const visibleCards = cards.filter((c) => c.style.display !== "none");
    const shouldOpen = !visibleCards.every((c) => c.classList.contains("is-open"));
    visibleCards.forEach((card) => setCardOpen(card, shouldOpen));
    expandAllBtn.textContent = shouldOpen ? "Collapse All" : "Expand All";
  });

  function applyFilters() {
    const query = searchQuery.trim().toLowerCase();
    let visibleCount = 0;

    cards.forEach((card) => {
      const categories = (card.dataset.category || "").split(/\s+/);
      const matchesCategory = activeCategory === "all" || categories.includes(activeCategory);
      const matchesQuery = !query || card.textContent.toLowerCase().includes(query);
      const show = matchesCategory && matchesQuery;

      card.style.display = show ? "" : "none";
      if (!show && card.classList.contains("is-open")) {
        setCardOpen(card, false);
      }
      if (show) visibleCount += 1;
    });

    emptyState.hidden = visibleCount > 0;
    if (!query && activeCategory === "all") {
      resultCount.textContent = `Showing all ${visibleCount} questions`;
    } else {
      resultCount.textContent = `${visibleCount} ${visibleCount === 1 ? "question" : "questions"} found`;
    }

    clearSearchBtn.hidden = !query;
    updateExpandAllLabel();
  }

  // Category tabs
  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      activeCategory = tab.dataset.category;
      tabs.forEach((t) => {
        const selected = t === tab;
        t.classList.toggle("is-active", selected);
        t.setAttribute("aria-selected", selected ? "true" : "false");
      });
      applyFilters();
    });
  });

  // Search input
  searchInput.addEventListener("input", (e) => {
    searchQuery = e.target.value;
    applyFilters();
  });

  clearSearchBtn.addEventListener("click", () => {
    searchQuery = "";
    searchInput.value = "";
    applyFilters();
    searchInput.focus();
  });

  resetFiltersBtn?.addEventListener("click", () => {
    activeCategory = "all";
    searchQuery = "";
    searchInput.value = "";
    tabs.forEach((t, i) => {
      t.classList.toggle("is-active", i === 0);
      t.setAttribute("aria-selected", i === 0 ? "true" : "false");
    });
    applyFilters();
  });

  // Recalculate open panels on window resize
  window.addEventListener("resize", () => {
    cards.forEach((card) => {
      if (card.classList.contains("is-open")) {
        const panel = card.querySelector(".faq-panel");
        panel.style.maxHeight = `${panel.scrollHeight}px`;
      }
    });
  });

  // Question form validation & feedback
  const form = document.getElementById("faqQuestionForm");
  const statusBox = document.getElementById("faqFormStatus");

  function showError(inputId, message) {
    const input = document.getElementById(inputId);
    const errorEl = document.querySelector(`.faq-error[data-for="${inputId}"]`);
    if (input) input.classList.toggle("is-invalid", Boolean(message));
    if (errorEl) errorEl.textContent = message || "";
  }

  form?.addEventListener("submit", (e) => {
    e.preventDefault();
    statusBox.hidden = true;

    const name = document.getElementById("faqName").value.trim();
    const email = document.getElementById("faqEmail").value.trim();
    const subject = document.getElementById("faqSubject").value.trim();
    const message = document.getElementById("faqMessage").value.trim();

    let valid = true;
    showError("faqName", name ? "" : "Please enter your name.");
    if (!name) valid = false;

    const emailOk = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email);
    showError("faqEmail", emailOk ? "" : "Please enter a valid email address.");
    if (!emailOk) valid = false;

    showError("faqSubject", subject ? "" : "Please enter a short subject.");
    if (!subject) valid = false;

    showError("faqMessage", message.length >= 10 ? "" : "Please write at least 10 characters.");
    if (message.length < 10) valid = false;

    if (!valid) return;

    // Replace with a fetch() POST to your Django support endpoint when wired up
    statusBox.textContent =
      "Thanks! Your question has been noted. You can also reach support@the-spotlight.net for direct assistance.";
    statusBox.hidden = false;
    form.reset();
  });

  applyFilters();
}); 