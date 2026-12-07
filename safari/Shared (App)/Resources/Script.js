function show(platform, enabled) {
    document.body.classList.add(`platform-${platform}`);

    if (typeof enabled === "boolean") {
        document.body.classList.toggle(`state-on`, enabled);
        document.body.classList.toggle(`state-off`, !enabled);
    } else {
        document.body.classList.remove(`state-on`);
        document.body.classList.remove(`state-off`);
    }
}

// Résultat de la vérification faite au lancement (ViewController.swift).
function box(ok, text) {
    const p = document.getElementById("box");
    p.textContent = text;
    p.className = ok ? "ok" : "ko";
}

function version(text) {
    document.getElementById("version").textContent = "Version " + text;
}

function openPreferences() {
    webkit.messageHandlers.controller.postMessage("open-preferences");
}

document.querySelector("button.open-preferences").addEventListener("click", openPreferences);
