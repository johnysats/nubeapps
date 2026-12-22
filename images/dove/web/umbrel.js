// Shortcuts to this Umbrel's own node in Settings > Find payments > Other server. umbrelOS gives
// these two apps the same address on every install. Neither has to be installed to use Dove.
(() => {
  const NODES = [
    ["Electrs on this Umbrel", "tcp://10.21.21.10:50001", "Needs the Electrs app. No password."],
    ["Bitcoin node on this Umbrel", "bitcoind://user:password@10.21.21.8:8332", "Needs the Bitcoin Node app. Copy the RPC user and password from its connection details."],
  ];
  const input = document.getElementById("set-url");
  const card = document.createElement("div");
  card.className = "card examples";
  card.id = "umbrel-nodes";
  for (const [name, url, note] of NODES) {
    const button = document.createElement("button");
    button.type = "button";
    const title = document.createElement("span");
    title.append(Object.assign(document.createElement("b"), { textContent: name }));
    button.append(title, Object.assign(document.createElement("code"), { textContent: url }), Object.assign(document.createElement("small"), { textContent: note }));
    button.onclick = () => {
      input.value = url;
      input.focus();
      const login = "user:password";
      const at = url.indexOf(login);
      if (at >= 0) input.setSelectionRange(at, at + login.length);
    };
    card.append(button);
  }
  document.getElementById("set-examples").before(card);
  input.placeholder = "ssl://192.168.1.10:50002";
})();
