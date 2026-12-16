// No private data or authentication tags in shared storage. A signal only
// requests a check. The server decides whether the old document may resume.
(() => {
  const key = "beedesk:check-login"
  const body = document.body
  const {check, binding, login} = body.dataset
  let seen = crypto.randomUUID()
  try { localStorage.setItem(key, seen) } catch {}
  if (!check) return

  let generation = 0
  function hide() {
    generation++
    body.hidden = true
  }
  async function verify() {
    hide()
    if (document.hidden) return
    const mine = generation
    let valid = false
    try {
      const response = await fetch(check, {
        method: "HEAD", cache: "no-store", redirect: "error",
        headers: {"X-Desk-Page": binding},
      })
      valid = response.status === 204
    } catch {}
    if (generation !== mine || document.hidden) return
    if (valid) body.hidden = false
    else {
      body.replaceChildren()
      location.replace(login)
    }
  }
  function sync() {
    try {
      const latest = localStorage.getItem(key)
      if (latest !== seen) {
        seen = latest
        verify()
      }
    } catch {}
  }
  window.addEventListener("storage", sync)
  // Some browsers keep several documents visible without a focus event.
  // A missed signal costs only a local nonce comparison until it changes.
  setInterval(() => { if (!document.hidden) sync() }, 1000)
  window.addEventListener("pagehide", hide)
  window.addEventListener("pageshow", event => { if (event.persisted) verify() })
  document.addEventListener("freeze", hide)
  document.addEventListener("resume", verify)
  document.addEventListener("visibilitychange", verify)
  window.addEventListener("focus", verify)
  verify()
})()
