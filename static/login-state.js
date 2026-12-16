// No private data or authentication tags in shared storage. A signal only
// requests a check. The server decides whether the old document may resume.
(() => {
  const key = "beedesk:check-login"
  const body = document.body
  const {check, binding, stamp, login} = body.dataset
  let seen = crypto.randomUUID()
  try { localStorage.setItem(key, seen) } catch {}
  if (!check) return

  let frozen = false
  let generation = 0
  function hide() {
    generation++
    body.hidden = true
  }
  async function verify() {
    hide()
    if (frozen || document.hidden) return
    const mine = generation
    let status
    try {
      const response = await fetch(check, {
        method: "HEAD", cache: "no-store", redirect: "error",
        headers: {"X-Desk-Page": binding, "X-Desk-Stamp": stamp},
      })
      status = response.status
    } catch {}
    if (generation !== mine || document.hidden) return
    if (status === 204) body.hidden = false
    else {
      body.replaceChildren()
      location.replace(status === 409 || status === 404 ? check : login)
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
  function suspend() {
    frozen = true
    hide()
  }
  function resume() {
    frozen = false
    verify()
  }
  // A check from another tab must not replace a form submission's redirect.
  document.addEventListener("submit", suspend)
  window.addEventListener("pagehide", suspend)
  window.addEventListener("pageshow", event => { if (event.persisted) resume() })
  document.addEventListener("freeze", suspend)
  document.addEventListener("resume", resume)
  document.addEventListener("visibilitychange", verify)
  window.addEventListener("focus", verify)
  verify()
})()
