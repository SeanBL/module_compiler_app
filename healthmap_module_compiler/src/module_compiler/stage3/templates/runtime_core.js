// runtime_core.js

// -------------------------
// Theme Presets
// -------------------------

const MODULE_THEMES = [
  {
    name: "blue",
    bg: "#eef4ff",
    bgHover: "#e2edff",
    text: "#173b67",
    border: "#c7d7f5",
    activeBg: "#2f6fed"
  },
  {
    name: "green",
    bg: "#eef8ec",
    bgHover: "#e4f3e0",
    text: "#24512c",
    border: "#cfe6cc",
    activeBg: "#4b9b52"
  },
  {
    name: "teal",
    bg: "#eaf8f6",
    bgHover: "#dcf1ee",
    text: "#14534c",
    border: "#c7e8e2",
    activeBg: "#1f9d8b"
  },
  {
    name: "purple",
    bg: "#f3efff",
    bgHover: "#ebe4ff",
    text: "#4b3472",
    border: "#d8cdf5",
    activeBg: "#7b57d1"
  },
  {
    name: "orange",
    bg: "#fff3e8",
    bgHover: "#ffe8d6",
    text: "#7a4317",
    border: "#f5d2b8",
    activeBg: "#e6842a"
  }
];

function getThemeForModule(moduleId) {
  const themes = MODULE_THEMES;

  const numericId = parseInt(moduleId, 10);

  if (Number.isFinite(numericId)) {
    return themes[Math.abs(numericId) % themes.length];
  }

  console.warn("⚠️ Invalid moduleId for theme:", moduleId);
  return themes[0];
}

function applyModuleTheme(theme) {
  if (!theme) {
    console.error("❌ Theme is undefined — using fallback");
    theme = MODULE_THEMES[0];
  }

  const root = document.documentElement;

  root.style.setProperty("--engage-btn-bg", theme.bg);
  root.style.setProperty("--engage-btn-bg-hover", theme.bgHover);
  root.style.setProperty("--engage-btn-text", theme.text);
  root.style.setProperty("--engage-btn-border", theme.border);
  root.style.setProperty("--engage-btn-active-bg", theme.activeBg);
}

// -------------------------
// Load Module JSON
// -------------------------

function loadLocalJSON(path) {
  const xhr = new XMLHttpRequest();
  xhr.open("GET", path, false); // synchronous (safe for local)
  xhr.send(null);

  if (xhr.status === 200 || xhr.status === 0) {
    return JSON.parse(xhr.responseText);
  } else {
    throw new Error("Failed to load JSON");
  }
}

// -------------------------
// Menu Section Builder
// -------------------------

function getMenuSections() {
  const sections = [];
  let visibleIndex = 0;

  let inlineQuizCount = 0;

  RuntimeState.slides.forEach((slide, slideIndex) => {

    const isQuiz =
      typeof slide.type === "string" &&
      slide.type.toLowerCase() === "quiz";

    if (isQuiz) {
      const scope = (slide.quiz_scope || "inline").toLowerCase();

      const prevSlide = RuntimeState.slides[slideIndex - 1];

      const prevIsSameQuiz =
        prevSlide &&
        prevSlide.type === "quiz" &&
        (prevSlide.quiz_scope || "inline").toLowerCase() === scope;

      // 🚫 Skip if this is NOT the first in a group
      if (prevIsSameQuiz) return;

      let displayTitle = "";

      if (scope === "inline") {
        inlineQuizCount++;
        displayTitle = `Inline Quiz ${inlineQuizCount}`;
      } else if (scope === "application") {
        displayTitle = "Application Quiz";
      } else if (scope === "final") {
        displayTitle = "Final Quiz";
      } else {
        displayTitle = "Quiz";
      }

      sections.push({
        slideIndex,
        label: `1.${visibleIndex}`,
        title: displayTitle
      });

      visibleIndex++;
      return;
    }

    // -------------------------
    // NORMAL HEADER LOGIC
    // -------------------------

    const rawHeader = slide?.header;

    if (!rawHeader || typeof rawHeader !== "string") return;

    const header = rawHeader.trim();
    if (!header) return;

    const normalized = header.toLowerCase();

    const isContinuation =
      normalized.includes("(continue)") ||
      normalized.includes("(continued)") ||
      normalized.endsWith("continue") ||
      normalized.endsWith("continued");

    if (isContinuation && !slide.menu_header) return;

    sections.push({
      slideIndex,
      label: `1.${visibleIndex}`,
      title: header
    });

    visibleIndex++;
  });

  sections.push({
    slideIndex: null,
    label: "",
    title: "Disclaimer",
    special: "disclaimer"
  });

  return sections;
}

// -------------------------
// Slide Index Safety
// -------------------------

function getMaxSlideIndex() {
  return RuntimeState.slides.length - 1;
}

function findFirstOptionalAfter(decisionIndex) {

  for (
    let i = decisionIndex + 1;
    i < RuntimeState.slides.length;
    i++
  ) {

    if (RuntimeState.slides[i]?.optional === true) {
      return i;
    }

  }

  return null;
}

// -------------------------
// Optional Slide
// -------------------------

function findFirstNonOptionalAfterOptionalBlock(decisionIndex) {

  let foundOptional = false;

  for (
    let i = decisionIndex + 1;
    i < RuntimeState.slides.length;
    i++
  ) {

    const slide = RuntimeState.slides[i];

    if (slide?.optional === true) {
      foundOptional = true;
      continue;
    }

    if (foundOptional) {
      return i;
    }

  }

  return null;
}

function getVisibleSlidePosition(slideIndex) {

  let visibleCount = 0;

  for (let i = 0; i <= slideIndex; i++) {

    const slide = RuntimeState.slides[i];

    if (slide?.optional === true) {
      continue;
    }

    visibleCount++;
  }

  return visibleCount;
}

function getVisibleSlideTotal() {

  return RuntimeState.slides.filter(slide =>
    slide?.optional !== true
  ).length;
}

// -------------------------
// Navigation Setup
// -------------------------

function setupNavigation() {

  if (RuntimeState._navSetupDone) return;
  RuntimeState._navSetupDone = true;

  document.body.addEventListener("click", (event) => {

    const btn = event.target.closest("[data-nav]");
    if (!btn) return;

    // Tiny improvement:
    // only allow clicks from the actual nav shells
    if (!btn.closest("[data-nav-root]")) return;

    const action = btn.dataset.nav;

    /* -------------------------
       PREVIOUS
    ------------------------- */

    if (action === "prev") {
      const currentSlide = RuntimeState.slides[RuntimeState.currentIndex];
      if (
        RuntimeState.slides[RuntimeState.currentIndex]?.type === "quiz" &&
        (RuntimeState.slides[RuntimeState.currentIndex].quiz_scope || "inline") === "final"
      ) {

        // Move backward using cursor
        if (RuntimeState.finalCursor > 0) {
          RuntimeState.finalCursor--;
        }

        closeDrawer();
        saveProgress();
        renderSlide();
        return;
      }

      if (
        RuntimeState.branchReturnIndex !== null &&
        currentSlide?.optional !== true
      ) {

        RuntimeState.currentIndex =
          RuntimeState.branchReturnIndex;

        RuntimeState.branchReturnIndex = null;

        closeDrawer();
        saveProgress();
        renderSlide();
        return;
      }

      if (RuntimeState.currentIndex > 0) {
        RuntimeState.currentIndex--;
        closeDrawer();
        saveProgress();
        renderSlide();
      }

      return;
    }

    /* -------------------------
       NEXT
    ------------------------- */

    if (action === "next") {

      const resultsIndex = getResultsSlideIndex();

      // Allow moving past results if there are more slides
      if (
        RuntimeState.currentIndex === resultsIndex &&
        resultsIndex === RuntimeState.slides.length - 1
      ) {
        return;
      }

      const slide = RuntimeState.slides[RuntimeState.currentIndex];

      // Prevent skipping unfinished Engage 2
      if (slide?.type === "engage_2") {

        const engage =
          RuntimeState.engageState?.[RuntimeState.currentIndex];

        if (!engage?.completed) {

          showToast(
            "Please complete this activity before moving to the next slide."
          );

          return;

        }

      }

      // Prevent skipping unanswered FINAL quiz questions
      if (slide?.type === "quiz" && (slide.quiz_scope || "inline") === "final") {

        let effectiveSlideIndex = RuntimeState.currentIndex;

        if (slide?.type === "quiz" && (slide.quiz_scope || "inline") === "final") {
          const mapped = RuntimeState.final.questionOrder?.[RuntimeState.finalCursor];
          if (typeof mapped === "number") {
            effectiveSlideIndex = mapped;
          }
        }

        const state = RuntimeState.quizState?.[effectiveSlideIndex]?.[0];

        if (!state || !state.submitted) {
          alert("Please answer the quiz question before continuing.");
          return;
        }

        // ✅ Move cursor (NOT slide index)
        RuntimeState.finalCursor++;
        console.log("NEXT CLICK -> finalCursor:", RuntimeState.finalCursor, "currentIndex:", RuntimeState.currentIndex);

        const total = RuntimeState.final.questionOrder.length;

        if (RuntimeState.finalCursor >= total) {
          RuntimeState.currentIndex = getResultsSlideIndex();
        }

        closeDrawer();
        saveProgress();
        renderSlide();
        return;
      }

      const maxIndex = getMaxSlideIndex();

      if (RuntimeState.currentIndex < maxIndex) {
        RuntimeState.currentIndex++;
        closeDrawer();
        saveProgress();
        renderSlide();
      }

      return;
    }

    /* -------------------------
      EXIT
    ------------------------- */

    if (action === "exit") {
      RuntimeBridge.exit();
      return;
    }
    
    /* -------------------------
       MENU
    ------------------------- */

    if (action === "menu") {
      openDrawer("menu");
      return;
    }

  });

}

// -------------------------
// Slide Rendering Dispatcher
// -------------------------

async function renderSlide() {

  const container = document.getElementById("slide-container");

  /* -------------------------
     FADE OUT (start)
  ------------------------- */

  container.classList.add("slide-fade-out");

  setTimeout(() => {
    (async () => {

      closeDrawer();
      document.body.style.overflow = "";

      container.innerHTML = "";
      container.scrollTop = 0;

      const resultsIndex = getResultsSlideIndex();

      if (resultsIndex !== null && RuntimeState.currentIndex === resultsIndex) {
        renderFinalResults(container);
        updateNavigationUI();
        updateDrawerActiveState();
      } else {

        const slide = RuntimeState.slides[RuntimeState.currentIndex];
        if (!slide) return;

        await dispatchSlide(slide, container);
        updateNavigationUI();
        updateDrawerActiveState();
      }

      container.classList.remove("slide-fade-out");

    })().catch(err => {
      console.error("RENDER ERROR:", err);
    });

  }, 120);// small delay = smooth but fast
}

async function dispatchSlide(slide, container) {
  switch (slide.type) {

    case "panel":
      await renderPanel(slide, container);
      break;

    case "engage_1":
      renderEngage1(slide, container);
      break;

    case "engage_2":
      renderEngage2(slide, container);
      break;

    case "decision":
      renderDecision(slide, container);
      break;

    case "quiz":
      renderQuiz(slide, container);
      break;

    default:
      renderUnknown(slide, container);
  }
}

// -------------------------
// Update Navigation UI
// -------------------------

function updateNavigationUI() {

  const prevBtns = document.querySelectorAll('[data-nav="prev"]');
  const nextBtns = document.querySelectorAll('[data-nav="next"]');
  const counters = document.querySelectorAll('[data-role="counter"]');
  const progressFills = document.querySelectorAll('[data-role="progress-fill"]');

  const maxIndex = getMaxSlideIndex();

  const resultsIndex = getResultsSlideIndex();

  const isResultsPage =
    resultsIndex !== null &&
    RuntimeState.currentIndex === resultsIndex;


  /* -------------------------
    RESULTS PAGE LOCK
  ------------------------- */

  if (isResultsPage) {

    prevBtns.forEach(btn => {
      btn.style.display = "none";
    });

    nextBtns.forEach(btn => {
      btn.style.display = "none";
    });

  } else {

    prevBtns.forEach(btn => {
      btn.style.display = "";
    });

    nextBtns.forEach(btn => {
      btn.style.display = "";
    });

  }

  /* -------------------------
     PREV BUTTON STATE
  ------------------------- */

  const disablePrev = RuntimeState.currentIndex === 0;

  prevBtns.forEach(btn => {
    btn.disabled = disablePrev;
  });

  /* -------------------------
     NEXT BUTTON STATE
  ------------------------- */

  let disableNext =
    RuntimeState.currentIndex === maxIndex;

  const slide = RuntimeState.slides[RuntimeState.currentIndex] || null;

  const isDecision = slide?.type === "decision";

  let effectiveSlideIndex = RuntimeState.currentIndex;

  if (slide?.type === "quiz" && (slide.quiz_scope || "inline") === "final") {
    const mapped = RuntimeState.final.questionOrder?.[RuntimeState.finalCursor];

    if (typeof mapped === "number") {
      effectiveSlideIndex = mapped;
    }

    const state = RuntimeState.quizState?.[effectiveSlideIndex]?.[0];

    if (!state || !state.submitted) {
      disableNext = true;
    }
  }

  nextBtns.forEach(btn => {
    btn.disabled = disableNext;
  });

  if (isDecision) {

    nextBtns.forEach(btn => {
      btn.style.display = "none";
    });

  } else {

    nextBtns.forEach(btn => {
      btn.style.display = "";
    });

  }

  /* -------------------------
     SLIDE COUNT
  ------------------------- */

  const currentSlide =
    RuntimeState.slides[RuntimeState.currentIndex];

  const isFinalQuiz =
    currentSlide?.type === "quiz" &&
    (currentSlide.quiz_scope || "inline") === "final";

  const totalSlides = getVisibleSlideTotal();

  counters.forEach(counter => {

    if (isFinalQuiz) {
      counter.style.visibility = "hidden";
      return;
    }

    counter.style.visibility = "visible";

    let displayPosition;

    if (currentSlide?.optional === true) {

      let decisionIndex = RuntimeState.currentIndex;

      while (
        decisionIndex > 0 &&
        RuntimeState.slides[decisionIndex]?.optional === true
      ) {
        decisionIndex--;
      }

      displayPosition =
        getVisibleSlidePosition(decisionIndex);

    } else {

      displayPosition =
        getVisibleSlidePosition(RuntimeState.currentIndex);

    }

    counter.textContent =
      `${displayPosition} / ${totalSlides}`;
  });

  /* -------------------------
     PROGRESS BAR
  ------------------------- */

  let progressPosition;

  if (currentSlide?.optional === true) {

    let decisionIndex = RuntimeState.currentIndex;

    while (
      decisionIndex > 0 &&
      RuntimeState.slides[decisionIndex]?.optional === true
    ) {
      decisionIndex--;
    }

    progressPosition =
      getVisibleSlidePosition(decisionIndex);

  } else {

    progressPosition =
      getVisibleSlidePosition(RuntimeState.currentIndex);

  }

  const progress =
    totalSlides > 0
      ? (progressPosition / totalSlides) * 100
      : 0;

  progressFills.forEach(fill => {

    const parent = fill.parentElement;

    if (parent.classList.contains("vertical")) {

      /* sidebar progress */
      fill.style.height = progress + "%";
      fill.style.width = "100%";

    } else {

      /* bottom bar progress */
      fill.style.width = progress + "%";
      fill.style.height = "100%";

    }

  });

}

// -------------------------
// Shared Content Block Renderer
// -------------------------

function applyRgbColor(element, modifiers) {
  // Named colors keep their existing CSS cascade and beat hex in one list.
  if (modifiers.some(value => ["blue", "red", "green"].includes(value))) return;
  let color = null;
  for (const value of modifiers) {
    // The length check also rejects a trailing newline (JS $ allows one).
    if (typeof value === "string" && value.length === 13 &&
        /^color:#[0-9a-fA-F]{6}$/.test(value)) {
      color = value.slice(6).toLowerCase();
    }
  }
  if (color !== null) element.style.color = color;
}

function appendInlineStyledText(element, text = "") {

  const stylePattern =
    /\[STYLE=([^\]]+)\](.*?)\[\/STYLE\]/gi;

  let lastIndex = 0;
  let match;

  while ((match = stylePattern.exec(text)) !== null) {

    // Add normal text before the styled portion
    if (match.index > lastIndex) {
      element.appendChild(
        document.createTextNode(
          text.slice(lastIndex, match.index)
        )
      );
    }

    // Add the styled portion
    const span = document.createElement("span");
    span.textContent = match[2];

    const modifiers = match[1]
      .split(",")
      .map(value => value.trim().toLowerCase())
      .filter(Boolean);

    if (modifiers.includes("italic")) {
      span.classList.add("italic-text");
    }

    if (modifiers.includes("bold")) {
      span.classList.add("bold-text");
    }

    if (modifiers.includes("blue")) {
      span.classList.add("blue-text");
    }

    if (modifiers.includes("red")) {
      span.classList.add("red-text");
    }

    if (modifiers.includes("green")) {
      span.classList.add("green-text");
    }

    applyRgbColor(span, modifiers);
    element.appendChild(span);

    lastIndex = stylePattern.lastIndex;
  }

  // Add normal text after the final styled portion
  if (lastIndex < text.length) {
    element.appendChild(
      document.createTextNode(
        text.slice(lastIndex)
      )
    );
  }
}

async function renderContentBlock({
  textArray = [],
  imageSrc = null,
  alt = "",
  panelPdf = null,
  itemPdf = null,
  imagePosition = "right"
}) {
  console.log("🚨 NEW renderContentBlock version running");
  console.log("🚨 TEST CHANGE WORKED");
  // 🔥 OUTER CONTAINER (THIS controls layout)
  const container = document.createElement("div");
  container.className = "panel-content";

  if (imagePosition === "left") {
    container.classList.add("image-left");
  }

  const imageOnlyCenter =
    imagePosition === "center";

  // -------------------------
  // RESOURCE BUTTONS (SHARED DATA SOURCE)
  // -------------------------
  if (RuntimeState.slides[RuntimeState.currentIndex]?.header === "Additional Resources") {

    const resources = RuntimeState.resources || [];

    const buttonContainer = document.createElement("div");
    buttonContainer.style.display = "flex";
    buttonContainer.style.flexDirection = "column";
    buttonContainer.style.gap = "0.6rem";

    resources.forEach(resource => {
      if (!resource || !resource.file) return;

      const filePath = `assets/resources/${resource.file}`;
      const label = resource.label || resource.file;

      const btn = document.createElement("a");
      btn.href = filePath;
      btn.textContent = `📄 ${label}`;
      btn.target = "_blank";

      const rootStyles = getComputedStyle(document.documentElement);
      // Theme styling
      btn.style.padding = "0.75rem 1rem";
      btn.style.background = rootStyles.getPropertyValue("--engage-btn-bg");
      btn.style.color = rootStyles.getPropertyValue("--engage-btn-text");
      btn.style.border = `1px solid ${rootStyles.getPropertyValue("--engage-btn-border")}`;
      btn.style.borderRadius = "8px";
      btn.style.textDecoration = "none";
      btn.style.fontWeight = "500";
      btn.style.transition = "all 0.15s ease";
      btn.style.cursor = "pointer";

      btn.addEventListener("mouseenter", () => {
        btn.style.background = rootStyles.getPropertyValue("--engage-btn-bg-hover");
      });

      btn.addEventListener("mouseleave", () => {
        btn.style.background = rootStyles.getPropertyValue("--engage-btn-bg");
      });

      btn.addEventListener("mousedown", () => {
        btn.style.transform = "scale(0.97)";
      });

      btn.addEventListener("mouseup", () => {
        btn.style.transform = "scale(1)";
      });

      buttonContainer.appendChild(btn);
    });

    return buttonContainer;
  }

  // -------------------------
  // TEXT BLOCK
  // -------------------------
  const textBlock = document.createElement("div");
  textBlock.className = "panel-content-block";

  if (textArray.length) {
    const textWrapper = document.createElement("div");
    textWrapper.className = "engage-text";

    textArray.forEach(item => {
      if (!item) return;

      if (typeof item === "string") {
        const p = document.createElement("p");
        p.textContent = item;
        textWrapper.appendChild(p);
        return;
      }

      if (item.type === "paragraph") {
        const p = document.createElement("p");

        const rawText = item.text || "";

        const legacyImageOnlyCenter =
          rawText.includes("[IMAGE_ONLY_CENTER]");

        const cleanText = rawText
          .replace("[IMAGE_ONLY_CENTER]", "")
          .trim();

        appendInlineStyledText(
          p,
          cleanText
        );

        const paragraphModifiers = Array.isArray(item.modifiers)
          ? item.modifiers
          : [];

        // -------------------------
        // MODIFIERS
        // -------------------------
        if (Array.isArray(paragraphModifiers)) {

          if (paragraphModifiers.includes("italic")) {
            p.classList.add("italic-text");
          }

          if (paragraphModifiers.includes("bold")) {
            p.classList.add("bold-text");
          }

          if (paragraphModifiers.includes("blue")) {
            p.classList.add("blue-text");
          }

          if (paragraphModifiers.includes("red")) {
            p.classList.add("red-text");
          }

          if (paragraphModifiers.includes("green")) {
            p.classList.add("green-text");
          }

          if (paragraphModifiers.includes("center")) {
            p.classList.add("center-text");
          }

        }

        applyRgbColor(p, paragraphModifiers);

        if (imageOnlyCenter || legacyImageOnlyCenter) {
          textBlock.style.display = "none";
        }

        textWrapper.appendChild(p);
      }

      else if (item.type === "bullets") {

        const ul = document.createElement("ul");

        item.items.forEach(bullet => {

          const li = document.createElement("li");

          appendInlineStyledText(
            li,
            bullet.text || ""
          );

          const modifiers = Array.isArray(bullet.modifiers)
            ? bullet.modifiers
            : [];

          if (modifiers.includes("italic")) {
            li.classList.add("italic-text");
          }

          if (modifiers.includes("bold")) {
            li.classList.add("bold-text");
          }

          if (modifiers.includes("blue")) {
            li.classList.add("blue-text");
          }

          if (modifiers.includes("red")) {
            li.classList.add("red-text");
          }

          if (modifiers.includes("green")) {
            li.classList.add("green-text");
          }

          if (modifiers.includes("center")) {
            li.classList.add("center-text");
          }

          applyRgbColor(li, modifiers);
          ul.appendChild(li);

        });

        textWrapper.appendChild(ul);

      }
    });

    // -------------------------
    // PDF LINK
    // -------------------------

    const pdf = itemPdf || panelPdf;

    if (pdf) {

      const link = document.createElement("a");

      link.href = `assets/resources/${pdf}`;
      link.textContent = pdf.replace(/\.pdf$/i, "");
      link.target = "_blank";

      link.style.display = "inline-block";
      link.style.marginTop = "0.75rem";
      link.style.fontSize = "0.95rem";

      textWrapper.appendChild(link);
    }

    textBlock.appendChild(textWrapper);
  }

  // Always append text
  container.appendChild(textBlock);

  // -------------------------
  // IMAGE BLOCK (SEPARATE!)
  // -------------------------
  if (imageSrc) {

    const imageBlock = document.createElement("div");
    imageBlock.className = "panel-content-block";

    if (textBlock.style.display === "none") {
      imageBlock.style.width = "100%";
      imageBlock.style.display = "flex";
      imageBlock.style.justifyContent = "center";
    }

    // -------------------------
    // Detect Media Type
    // -------------------------

    const extension = imageSrc
      .split(".")
      .pop()
      .toLowerCase();

    const isVideo = ["mp4", "webm"].includes(extension);

    // ==================================================
    // VIDEO
    // ==================================================

    if (isVideo) {

      const video = document.createElement("video");

      video.src = imageSrc;

      const posterSrc =
        imageSrc.replace(/\.(mp4|webm)$/i, "_poster.jpg");

      video.poster = posterSrc;

      video.controls = true;
      video.playsInline = true;
      video.preload = "metadata";

      // Reuse existing image styling
      video.className = "panel-image";

      // Prevent giant videos
      video.style.width = "100%";
      video.style.maxWidth = "100%";
      video.style.borderRadius = "12px";

      imageBlock.appendChild(video);

    }

    // ==================================================
    // IMAGE
    // ==================================================

    else {

      const img = await createReadyImage(imageSrc, alt, "");

      const wrapper = document.createElement("div");
      wrapper.className = "image-wrapper";

      const overlay = document.createElement("div");
      overlay.className = "image-overlay";
      overlay.textContent = "Tap to expand";

      wrapper.addEventListener("click", () => {
        openImageViewer(img.src);
      });

      wrapper.appendChild(img);
      wrapper.appendChild(overlay);

      imageBlock.appendChild(wrapper);
    }

    container.appendChild(imageBlock);
  }

  return container;
}

// -------------------------
// Panel Renderer
// -------------------------

async function renderPanel(slide, container) {
  renderHeader(slide, container);

  const contentWrapper = document.createElement("div");
  contentWrapper.className = "panel-content";

  const block = await renderContentBlock({
    textArray: slide.body || [],
    imageSrc: slide.image ? `assets/${slide.image}` : null,
    alt: slide.header || "Slide image",
    imageClass: "panel-image",
    panelPdf: slide.panel_pdf || null,
    imagePosition: slide.image_position || "right"
  });

  contentWrapper.appendChild(block);
  container.appendChild(contentWrapper);
}

// -------------------------
// Decision Panel Renderer
// -------------------------

async function renderDecision(slide, container) {

  renderHeader(slide, container);

  const block = await renderContentBlock({
    textArray: slide.body || [],
    imageSrc: null,
    alt: ""
  });

  container.appendChild(block);

  const buttonRow = document.createElement("div");

  buttonRow.style.display = "flex";
  buttonRow.style.gap = "1rem";
  buttonRow.style.marginTop = "1.5rem";
  buttonRow.style.flexWrap = "wrap";

  slide.buttons.forEach((label, idx) => {

    const btn = document.createElement("button");

    btn.textContent = label;
    btn.className = "engage1-btn";

    btn.addEventListener("click", () => {

      const decisionIndex = RuntimeState.currentIndex;

      // Button 1
      if (idx === 0) {

        const target =
          findFirstOptionalAfter(decisionIndex);

        if (target !== null) {

          RuntimeState.currentIndex = target;

          saveProgress();
          renderSlide();
        }

        return;
      }

      // Button 2
      const target =
        findFirstNonOptionalAfterOptionalBlock(
          decisionIndex
        );

      if (target !== null) {

        RuntimeState.branchReturnIndex =
          decisionIndex;

        RuntimeState.currentIndex = target;

        saveProgress();
        renderSlide();
      }

    });

    buttonRow.appendChild(btn);

  });

  container.appendChild(buttonRow);
}

// -------------------------
// Disclaimer Page
// -------------------------
function renderDisclaimerPage() {
  const container = document.getElementById("slide-container");
  if (!container) return;

  closeDrawer();
  document.body.style.overflow = "";
  container.innerHTML = "";
  container.scrollTop = 0;

  const wrapper = document.createElement("div");
  wrapper.className = "panel-content disclaimer-content";

  // -------------------------
  // 🔙 BACK BUTTON
  // -------------------------
  const backBtn = document.createElement("button");
  backBtn.textContent = "← Back to Module";
  backBtn.className = "drawer-resource-btn";
  backBtn.style.marginBottom = "1rem";

  backBtn.addEventListener("click", () => {
    renderSlide();
  });

  wrapper.appendChild(backBtn);

  // -------------------------
  // HEADER
  // -------------------------
  const header = document.createElement("h2");
  header.textContent = "WiRED International Disclaimer";
  wrapper.appendChild(header);

  // -------------------------
  // TEXT CONTENT
  // -------------------------
  const textBlock = document.createElement("div");
  textBlock.className = "panel-content-block";

  const textWrapper = document.createElement("div");
  textWrapper.className = "engage-text";

  const paragraphs = [
    "Some WiRED Community Health Information modules may provide links to material prepared by other institutions. These are offered as a convenience. WiRED is not responsible for the content of this material, nor does WiRED endorse, warrant or guarantee the products, services or information described or offered.",
    "It is not WiRED's intention to provide specific medical advice to users of its modules. Instead we provide information to help users better understand health issues and the current approaches related to treatment, prevention, screening, and supportive care. WiRED urges users to consult with a qualified health care professional for diagnosis and answers to their personal medical questions.",
    "Use of This Information",
    "WiRED does not charge NGOs, community groups and other not-for-profit organizations for the use of this Community Health Information database. However, any individual or group wishing to use this material must receive written permission from WiRED before the material can be copied or displayed. Moreover, no individual or group using this material may charge for access. The material from the WiRED modules may not be revised, extracted or used outside the context of the modules as they appear in the original database.",
    "Contact Information",
    "WiRED International\nP.O. Box 371132\nMontara, CA 94037\nUSA\nEmail: CHIprogram@wiredinternational.org\nWeb: www.wiredinternational.org"
  ];

  paragraphs.forEach(text => {

    // -------------------------
    // 🧠 SECTION HEADERS
    // -------------------------
    if (
      text === "Use of This Information" ||
      text === "Contact Information"
    ) {
      const h3 = document.createElement("h3");
      h3.textContent = text;
      h3.style.marginTop = "1.2rem";
      h3.style.marginBottom = "0.4rem";
      h3.style.fontWeight = "600";
      textWrapper.appendChild(h3);
      return;
    }

    // -------------------------
    // NORMAL PARAGRAPH
    // -------------------------
    const p = document.createElement("p");
    p.textContent = text;
    p.style.marginBottom = "0.75rem";
    textWrapper.appendChild(p);
  });

  textBlock.appendChild(textWrapper);
  wrapper.appendChild(textBlock);
  container.appendChild(wrapper);

  // Disable navigation buttons (clean UX)
  document.querySelectorAll('[data-nav="prev"], [data-nav="next"]').forEach(btn => {
    btn.disabled = true;
  });
}

// -------------------------
// Unknown Slide Type
// -------------------------

function renderUnknown(slide, container) {
  const msg = document.createElement("p");
  msg.textContent = `Unsupported slide type: ${slide.type}`;
  container.appendChild(msg);
}

// -------------------------
// Shared Header Renderer
// -------------------------

function renderHeader(slide, container) {
  if (slide.show_header === false) return;
  if (!slide.header) return;

  const header = document.createElement("h2");
  header.className = "slide-header"; 
  header.textContent = slide.header;
  container.appendChild(header);
}

// -------------------------
// Image Viewer (Fullscreen)
// -------------------------

function openImageViewer(src) {
  const overlay = document.getElementById("image-viewer-overlay");
  const img = document.getElementById("image-viewer-img");

  if (!overlay || !img) return;

  img.src = src;
  overlay.classList.add("active");

  // Prevent background scroll
  document.body.style.overflow = "hidden";
}

function closeImageViewer() {
  const overlay = document.getElementById("image-viewer-overlay");
  if (!overlay) return;

  overlay.classList.remove("active");

  document.body.style.overflow = "";
}

document.addEventListener("DOMContentLoaded", () => {
  const overlay = document.getElementById("image-viewer-overlay");
  const closeBtn = document.getElementById("image-viewer-close");

  if (overlay) {
    overlay.addEventListener("click", (e) => {
      // Only close if clicking background (not image)
      if (e.target === overlay) {
        closeImageViewer();
      }
    });
  }

  if (closeBtn) {
    closeBtn.addEventListener("click", closeImageViewer);
  }
});

// -------------------------
// Toast Notification
// -------------------------

function showToast(message, duration = 3000) {

  let toast = document.getElementById("runtime-toast");

  if (!toast) {

    toast = document.createElement("div");
    toast.id = "runtime-toast";

    toast.style.position = "fixed";
    toast.style.left = "50%";
    toast.style.bottom = "90px";
    toast.style.transform = "translateX(-50%)";

    toast.style.background = "#173b67";
    toast.style.color = "#fff";

    toast.style.padding = "12px 20px";
    toast.style.borderRadius = "8px";

    toast.style.fontSize = "15px";
    toast.style.fontWeight = "500";

    toast.style.boxShadow = "0 4px 12px rgba(0,0,0,.25)";

    toast.style.opacity = "0";
    toast.style.transition = "opacity .25s ease";

    toast.style.zIndex = "9999";
    toast.style.pointerEvents = "none";

    document.body.appendChild(toast);

  }

  toast.textContent = message;

  toast.style.opacity = "1";

  clearTimeout(showToast._timer);

  showToast._timer = setTimeout(() => {
    toast.style.opacity = "0";
  }, duration);

}

window.showToast = showToast;
