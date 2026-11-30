// Keeps the booking summary and day buttons in step with what the client picks.
(function () {
  const form = document.getElementById("booking-form") || document.getElementById("reschedule-form");
  if (!form) return;

  const set = (id, text) => {
    const el = document.getElementById(id);
    if (el) el.textContent = text;
  };

  form.addEventListener("change", (event) => {
    const input = event.target;
    if (input.name === "service") {
      const d = input.dataset;
      set("sum-service", d.name);
      set("sum-price", d.price);
      set("sum-deposit", d.deposit);
      set("sum-duration", d.duration);
      set("sum-time", "Not chosen");
      const note = document.getElementById("patch-note");
      if (note) note.hidden = d.patch !== "1";
      showDetails(false);
    }
    if (input.name === "start") {
      set("sum-time", input.dataset.label);
      set("details-for", "For " + input.dataset.label + ". We only need these to confirm your booking and send your reminder.");
      showDetails(true);
    }
  });

  // details only appear once a time is picked
  function showDetails(show) {
    const step = document.getElementById("details-step");
    if (!step || step.hidden === !show) return;
    step.hidden = !show;
    if (show) {
      const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      step.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
    }
  }

  // arriving from the homepage calendar with a time already picked: land on the details form
  // once the preselected day's times have loaded (they push the page down)
  if (location.hash === "#details-step") {
    let done = false;
    document.body.addEventListener("htmx:afterSettle", () => {
      const step = document.getElementById("details-step");
      if (done || !step || step.hidden) return;
      done = true;
      step.scrollIntoView({ block: "start" });
    });
  }

  // show which day is selected
  form.addEventListener("click", (event) => {
    const day = event.target.closest(".day, .cal-free");
    if (!day || day.disabled) return;
    form.querySelectorAll(".day, .cal-free").forEach((b) => b.setAttribute("aria-pressed", "false"));
    day.setAttribute("aria-pressed", "true");
    set("sum-time", "Not chosen");
    showDetails(false);
  });
})();
