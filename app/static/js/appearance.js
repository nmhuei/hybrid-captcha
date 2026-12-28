// Optional controls. The login and verification flows work without this file.
(() => {
  const snow = document.getElementById("snow-toggle");
  const motion = matchMedia("(prefers-reduced-motion: reduce)");

  function updateSnow(paused) {
    document.documentElement.classList.toggle("snow-paused", paused);
    snow.title = paused ? "Resume animations" : "Pause animations";
    snow.setAttribute("aria-label", snow.title);
    snow.classList.toggle("is-off", paused);
    snow.hidden = motion.matches;
  }

  let paused = false;
  try { paused = localStorage.getItem("snow-paused") === "yes"; } catch {}
  updateSnow(paused);
  motion.addEventListener("change", () => updateSnow(paused));
  snow.addEventListener("click", () => {
    paused = !paused;
    updateSnow(paused);
    try { localStorage.setItem("snow-paused", paused ? "yes" : "no"); } catch {}
  });

  const reveal = document.querySelector(".reveal");
  if (!reveal) return;
  const input = document.getElementById(reveal.getAttribute("aria-controls"));
  const label = reveal.getAttribute("aria-label");
  function setVisible(visible) {
    input.type = visible ? "text" : "password";
    reveal.classList.toggle("is-off", visible);
    reveal.setAttribute("aria-label", visible ? label.replace("Show", "Hide") : label);
  }
  reveal.hidden = false;
  reveal.addEventListener("click", () => setVisible(input.type === "password"));
  input.form.addEventListener("submit", () => setVisible(false));
})();
