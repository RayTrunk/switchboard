(() => {
  "use strict";

  const form = document.getElementById("login-form");
  const elUser = document.getElementById("login-user");
  const elPass = document.getElementById("login-pass");
  const elErr = document.getElementById("login-error");
  const elBtn = document.getElementById("login-submit");

  function showErr(msg) {
    elErr.textContent = msg;
    elErr.classList.remove("hidden");
  }

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    elErr.classList.add("hidden");

    const username = elUser.value.trim();
    const password = elPass.value;
    if (!username || !password) {
      showErr("Bitte Benutzername und Passwort eingeben.");
      (username ? elPass : elUser).focus();
      return;
    }

    elBtn.disabled = true;
    elBtn.textContent = "Anmelden…";
    try {
      const res = await fetch("/api/auth/login", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "SwitchBoard",
        },
        body: JSON.stringify({ username, password }),
      });
      if (!res.ok) {
        let detail = `Anmeldung fehlgeschlagen (HTTP ${res.status}).`;
        try {
          const data = await res.json();
          if (data.detail) detail = String(data.detail);
        } catch (_) {}
        showErr(detail);
        elPass.value = "";
        elPass.focus();
        return;
      }
      window.location.href = "/admin";
    } catch (_) {
      showErr("Server nicht erreichbar. Bitte Verbindung prüfen.");
    } finally {
      elBtn.disabled = false;
      elBtn.textContent = "Anmelden";
    }
  });
})();
