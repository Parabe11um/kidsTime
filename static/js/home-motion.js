(() => {
  const home = document.querySelector("[data-home-motion]");
  const motion = matchMedia("screen and (min-width: 1024px) and (prefers-reduced-motion: no-preference)");
  if (!home || !motion.matches || typeof IntersectionObserver === "undefined") return;

  const revealTargets = "[data-home-reveal], .event-card";
  const observer = new IntersectionObserver((entries) => {
    let order = 0;
    for (const { target, isIntersecting } of entries) {
      if (!isIntersecting) continue;
      observer.unobserve(target);
      if (!target.classList.contains("is-home-reveal-pending")) continue;
      target.classList.remove("is-home-reveal-pending");
      if (!motion.matches) continue;
      target.style.setProperty("--home-reveal-delay", `${Math.min(order, 3) * 40}ms`);
      target.classList.add("is-home-revealing");
      order += 1;
    }
  });

  home.querySelectorAll(revealTargets).forEach((target) => {
    target.classList.add("is-home-reveal-pending");
    observer.observe(target);
  });

  const show = (block) => {
    block.classList.remove("is-home-reveal-pending", "is-home-revealing");
    block.style.removeProperty("--home-reveal-delay");
  };
  home.addEventListener("focusin", ({ target }) => {
    const block = target.closest(revealTargets);
    if (!block) return;
    observer.unobserve(block);
    show(block);
  });

  const finish = ({ target, animationName }) => {
    if (animationName === "home-block-reveal") show(target);
  };
  home.addEventListener("animationend", finish);
  home.addEventListener("animationcancel", finish);
})();
