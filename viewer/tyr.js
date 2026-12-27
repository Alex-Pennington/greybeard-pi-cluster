"use strict";
// The Tyr tab: loads the chat panel from the chat service on the signed-in route (SIGNED_IN in app.js). The
// panel's code is in the private repository tyr-cluster-window.
(function () {
  if (!SIGNED_IN) return;
  const root = byId("tyr-tab"), tab = Array.from(byId("views").children).find(button => button.dataset.view === "tyr");
  let delay = 0;

  function add(tag, more) {
    return new Promise((done, failed) => {
      const node = Object.assign(document.createElement(tag), more);
      node.onload = () => done(node);
      node.onerror = () => { node.remove(); failed(new Error()); };
      document.head.append(node);
    });
  }

  // While a question waits the tab's icon asks too.
  function asking(on) {
    byId("icon-svg").href = on ? "icon-ask.svg" : "icon.svg";
    byId("icon-png").href = on ? "icon-ask-32.png" : "icon-32.png";
  }

  async function mount() {
    try {
      // The script first: a sign-in page or an error page in its place defines nothing.
      const script = window.tyrPanel ? null : await add("script", {src: "../chat/panel.js"});
      if (!window.tyrPanel) {
        script.remove();
        throw new Error();
      }
      await add("link", {rel: "stylesheet", href: "../chat/panel.css"});
    } catch {
      root.replaceChildren(element("p", "The chat cannot be loaded: you are signed out, or its service is down. Trying again. "),
        signInLink());
      delay = Math.min(60000, delay * 2 || 2000);
      setTimeout(mount, delay);
      return;
    }
    root.replaceChildren();
    window.tyrPanel({root, tab, shown: () => view === "tyr",
      onViewChange: run => byId("views").addEventListener("click", run), signInLink, asking});
  }

  root.replaceChildren(element("p", "Loading the chat…"));
  mount();
})();
