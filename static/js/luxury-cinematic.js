(() => {
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (!document.body.classList.contains("jk-luxury")) return;

  const nav = document.querySelector(".jk-navbar");

  function initNavReveal() {
    if (!nav) return;
    const onScroll = () => {
      nav.classList.toggle("nav-scrolled", window.scrollY > 48);
    };
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });

    const collapse = document.getElementById("publicNavbar");
    if (collapse) {
      collapse.addEventListener("shown.bs.collapse", () => nav.classList.add("nav-revealed"));
      collapse.addEventListener("hidden.bs.collapse", () => {
        if (window.scrollY <= 48) nav.classList.remove("nav-revealed");
      });
    }
  }

  function initMagneticButtons() {
    if (reduceMotion) return;
    document.querySelectorAll(".btn-jk-accent, .btn-jk-outline, .btn-jk-primary").forEach((btn) => {
      btn.classList.add("btn-jk-magnetic");
      btn.addEventListener("mousemove", (e) => {
        const rect = btn.getBoundingClientRect();
        const x = e.clientX - rect.left - rect.width / 2;
        const y = e.clientY - rect.top - rect.height / 2;
        btn.style.setProperty("--mag-x", `${x * 0.12}px`);
        btn.style.setProperty("--mag-y", `${y * 0.12}px`);
        btn.classList.add("is-near");
      });
      btn.addEventListener("mouseleave", () => {
        btn.style.setProperty("--mag-x", "0px");
        btn.style.setProperty("--mag-y", "0px");
        btn.classList.remove("is-near");
      });
    });
  }

  function initHeroProperty3d() {
    if (reduceMotion) return;
    const root = document.getElementById("heroProperty3d");
    const stack = root?.querySelector(".hero-property-3d-stack");
    if (!root || !stack) return;

    root.addEventListener("mousemove", (e) => {
      const rect = root.getBoundingClientRect();
      const px = (e.clientX - rect.left) / rect.width - 0.5;
      const py = (e.clientY - rect.top) / rect.height - 0.5;
      stack.style.transform = `rotateY(${px * 10}deg) rotateX(${py * -8}deg) translateZ(0)`;
    });

    root.addEventListener("mouseleave", () => {
      stack.style.transform = "";
    });
  }

  function initCardTilt() {
    if (reduceMotion) return;
    document.querySelectorAll(".property-card, .category-tile, .why-card").forEach((card) => {
      card.addEventListener("mousemove", (e) => {
        const rect = card.getBoundingClientRect();
        const px = (e.clientX - rect.left) / rect.width - 0.5;
        const py = (e.clientY - rect.top) / rect.height - 0.5;
        card.style.transform = `translateY(-6px) rotateX(${py * -4}deg) rotateY(${px * 4}deg)`;
      });
      card.addEventListener("mouseleave", () => {
        card.style.transform = "";
      });
    });
  }

  initNavReveal();
  initMagneticButtons();
  initHeroProperty3d();
  initCardTilt();
})();
