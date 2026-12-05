const form = document.querySelector("#brief-form");
const runButton = document.querySelector("#run-button");
const notice = document.querySelector("#notice");
const results = document.querySelector("#results");
let currentPlan = null;
let currentEditPlanId = null;
let currentEditToken = "";

function editTokenKey(planId) {
  return `event-organizer-edit-token-${planId}`;
}

function rememberEditToken(planId, token) {
  currentEditPlanId = planId;
  currentEditToken = token || "";
  if (!token) return;
  try {
    localStorage.setItem(editTokenKey(planId), token);
  } catch {
    currentEditToken = token;
  }
}

function getEditToken(planId) {
  if (currentEditPlanId === planId && currentEditToken) return currentEditToken;
  try {
    return localStorage.getItem(editTokenKey(planId)) || "";
  } catch {
    return "";
  }
}

function cachedPlanKey(planId) {
  return `event-organizer-saved-plan-${planId}`;
}

function cachePlan(plan) {
  const storedPlan = { ...plan };
  delete storedPlan.edit_token;
  try {
    localStorage.setItem(cachedPlanKey(plan.id), JSON.stringify(storedPlan));
  } catch {
    return;
  }
}

const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
}[char]));

const safeUrl = (value) => {
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch {
    return "";
  }
};

const externalLink = (url, label, className = "") => {
  const href = safeUrl(url);
  return href
    ? `<a class="${className}" href="${escapeHtml(href)}" target="_blank" rel="noreferrer">${label}</a>`
    : "";
};

const emptyState = (message) => `<p class="empty-state">${escapeHtml(message)}</p>`;

function showNotice(message, isError = false) {
  notice.textContent = message;
  notice.classList.toggle("error", isError);
  notice.classList.remove("hidden");
  window.setTimeout(() => notice.classList.add("hidden"), 6000);
}

function countLabel(count, singular, plural = `${singular}s`) {
  return `${count} ${count === 1 ? singular : plural}`;
}

function formatDate(value) {
  if (!value) return "Date not listed";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return value;
  return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", year: "numeric" }).format(date);
}

function formatDateTime(value) {
  if (!value) return "Time not listed";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return value;
  return new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(date);
}

function statusClass(status) {
  return String(status || "failed").toLowerCase().replace(/[^a-z]+/g, "-").replace(/(^-|-$)/g, "");
}

function renderTrace(trace = []) {
  document.querySelector("#trace-count").textContent = countLabel(trace.length, "step");
  document.querySelector("#trace-list").innerHTML = trace.length
    ? trace.map((item, index) => `
      <article class="trace-step">
        <span class="trace-number ${statusClass(item.status)}">${String(index + 1).padStart(2, "0")}</span>
        <div class="trace-copy"><strong>${escapeHtml(item.step)}</strong><p>${escapeHtml(item.detail)}</p></div>
        <span class="trace-state ${statusClass(item.status)}">${escapeHtml(item.status || "done")}</span>
      </article>`).join("")
    : emptyState("No trace steps were recorded.");
}

function renderWarnings(warnings = []) {
  const list = document.querySelector("#warning-list");
  list.classList.toggle("hidden", warnings.length === 0);
  list.innerHTML = warnings.map((warning) => `<div class="warning-item"><span aria-hidden="true">!</span><p>${escapeHtml(warning)}</p></div>`).join("");
}

function renderHealth(health = {}) {
  const labels = {
    luma_city: "Luma city",
    luma_detail: "Luma detail",
    partner_calendars: "Partner calendars",
    web: "Web",
    x: "X",
  };
  document.querySelector("#health-list").innerHTML = Object.entries(labels).map(([key, label]) => {
    const state = health[key] || "failed";
    const descriptions = {
      live: "Fetched from the source during this run",
      cache: "Live fetch failed, so an earlier identical response was replayed",
      fallback: "Lower-confidence substitute evidence; verify before acting",
      failed: "Source unavailable and not silently replaced",
      skipped: "No partner company was supplied, so this connector was not run",
    };
    return `<span class="health-chip ${statusClass(state)}" title="${escapeHtml(descriptions[state] || descriptions.failed)}"><span class="chip-dot"></span>${escapeHtml(label)}<b>${escapeHtml(state)}</b></span>`;
  }).join("");
}

function eventCards(events) {
  return events.map((event) => {
      const isPast = event.start_at && new Date(event.start_at) < new Date();
      const hosts = (event.host_profiles || []).map((host) => host.handle
        ? externalLink(`https://x.com/${host.handle}`, `@${escapeHtml(host.handle)}`, "inline-link")
        : escapeHtml(host.name)).filter(Boolean);
      const cats = (event.categories || []).slice(0, 3).map((category) => `<span class="tag">${escapeHtml(category)}</span>`).join("");
      return `<article class="event-card">
        <div class="event-topline"><span class="event-kind ${isPast ? "past" : "upcoming"}">${isPast ? "PAST" : "UPCOMING"}</span><span>${escapeHtml(formatDate(event.start_at))}</span></div>
        <h4>${externalLink(event.url, escapeHtml(event.name), "card-link") || escapeHtml(event.name)}</h4>
        <p class="event-location">${escapeHtml(event.venue || "Venue not public")}${event.city ? ` · ${escapeHtml(event.city)}` : ""}</p>
        <div class="event-meta"><span>◉ ${escapeHtml(countLabel(Number(event.guest_count || 0), "guest"))}</span><span>${escapeHtml(event.calendar_name || event.source || "Luma event")}</span></div>
        ${hosts.length ? `<p class="host-line"><span>HOSTS</span>${hosts.join(", ")}</p>` : ""}
        ${cats ? `<div class="tag-row">${cats}</div>` : ""}
      </article>`;
  }).join("");
}

function renderEvents(events = [], formatHistory = []) {
  document.querySelector("#event-count").textContent = countLabel(events.length, "event");
  document.querySelector("#event-list").innerHTML = events.length
    ? eventCards(events)
    : emptyState("No local comparable events were found. Other-city partner formats are shown separately.");
  document.querySelector("#partner-format-history").classList.toggle("hidden", !formatHistory.length);
  document.querySelector("#partner-format-history-count").textContent = countLabel(formatHistory.length, "event");
  document.querySelector("#partner-format-history-list").innerHTML = formatHistory.length
    ? eventCards(formatHistory)
    : emptyState("No out-of-city partner format history was found.");
}

function renderVenues(venues = []) {
  document.querySelector("#venue-count").textContent = countLabel(venues.length, "venue");
  document.querySelector("#venue-list").innerHTML = venues.length
    ? venues.map((venue, index) => {
      const address = venue.address || "Address not listed";
      const location = venue.city && !address.toLowerCase().includes(venue.city.toLowerCase()) ? `${address} · ${venue.city}` : address;
      return `<article class="venue-card">
        <div class="venue-heading"><span class="rank-number">0${index + 1}</span><div><h4>${externalLink(venue.url, escapeHtml(venue.name), "card-link") || escapeHtml(venue.name)}${venue.source_type === "curated" ? '<span class="source-label">CURATED</span>' : venue.source_type === "partner-calendar" ? '<span class="source-label">PARTNER HISTORY</span>' : ""}</h4><p>${escapeHtml(location)}</p></div></div>
        <div class="venue-stats"><span><small>CAPACITY</small>${escapeHtml(venue.capacity || "Unknown")}</span><span><small>COST</small>${escapeHtml(venue.cost || "Ask venue")}</span></div>
        <p class="venue-fit">${escapeHtml(venue.fit || "")}</p>
        <div class="evidence-list"><span class="evidence-title">EVIDENCE</span>${(venue.evidence || []).map((item) => `<span class="evidence-item">↳ ${escapeHtml(item)}</span>`).join("") || '<span class="evidence-item">No event evidence yet</span>'}</div>
        <p class="verification-note">Verify availability, capacity, AV, insurance and total cost before booking.</p>
      </article>`;
    }).join("")
    : emptyState("No venue candidates yet. Add a city and try again.");
}

function renderPartners(partners = []) {
  document.querySelector("#partner-count").textContent = countLabel(partners.length, "partner");
  document.querySelector("#partner-list").innerHTML = partners.length
    ? partners.map((partner) => `<article class="partner-card">
      <div class="partner-card-top"><span class="partner-avatar">${escapeHtml((partner.name || "?").slice(0, 1).toUpperCase())}</span><span class="confidence ${statusClass(partner.confidence)}">${escapeHtml(partner.confidence || "exploratory")}</span></div>
      <h4>${escapeHtml(partner.name)}</h4><p class="partner-type">${escapeHtml(partner.type || "Potential collaborator")}</p>
      ${(partner.evidence || []).length ? `<div class="partner-evidence">${partner.evidence.map((item) => `<span>↳ ${escapeHtml(item)}</span>`).join("")}</div>` : ""}
      <p class="partner-angle">${escapeHtml(partner.angle || "")}</p>
      ${partner.url ? externalLink(partner.url, "Website ↗", "text-link") : ""}
      ${partner.x_url ? externalLink(partner.x_url, "View on X ↗", "text-link") : ""}
    </article>`).join("")
    : emptyState("No partner graph nodes yet.");
}

function renderResources(resources = []) {
  document.querySelector("#resource-count").textContent = countLabel(resources.length, "resource");
  document.querySelector("#resource-list").innerHTML = resources.length
    ? resources.map((resource) => {
      const kind = resource.kind === "x-host" ? "X HOST" : resource.kind === "x" ? "X · EXPLORATORY" : (resource.kind || "WEB").toUpperCase();
      const fullTitle = resource.title || resource.url || "Resource";
      const title = escapeHtml(fullTitle);
      const href = safeUrl(resource.url);
      const open = href ? `<a class="resource-card" href="${escapeHtml(href)}" target="_blank" rel="noopener">` : '<article class="resource-card">';
      const close = href ? "</a>" : "</article>";
      return `${open}
        <span class="resource-kind ${resource.kind === "x" || resource.kind === "x-host" ? "x-kind" : ""}">${escapeHtml(kind)}</span>
        <h4 title="${title}">${title}</h4>
        <p>${escapeHtml(resource.snippet || "Open resource")}</p>
      ${close}`;
    }).join("")
    : emptyState("No web or X resources were returned for this brief.");
}

function approvalLabel(approval) {
  if (approval.status === "approved — ready to send" || approval.status === "approved") return "Approved · ready to send";
  if (approval.status === "edited") return "Edited · still needs approval";
  return approval.status || "pending";
}

function renderApprovals(approvals = [], options = {}) {
  const editToken = !options.restored && currentPlan ? getEditToken(currentPlan.id) : "";
  const accessNote = document.querySelector("#approval-access-note");
  accessNote.textContent = options.restored
    ? "Restored copy from this device — decisions are unavailable because the server no longer has this plan."
    : "View-only link — open from the organizer's device to approve.";
  accessNote.classList.toggle("hidden", Boolean(editToken));
  document.querySelector("#approval-list").innerHTML = approvals.length
    ? approvals.map((approval) => {
      const terminal = ["approved — ready to send", "approved", "rejected"].includes(approval.status);
      return `<article class="approval-card ${terminal ? "is-decided" : ""}" data-approval-id="${escapeHtml(approval.id)}">
        <div class="approval-card-heading"><span class="approval-kind">${escapeHtml(approval.kind || "Draft")}</span><span class="approval-status ${statusClass(approval.status)}">${escapeHtml(approvalLabel(approval))}</span></div>
        <h4>${escapeHtml(approval.title)}</h4><p class="approval-why">${escapeHtml(approval.why || "")}</p>
        <label class="sr-only" for="draft-${escapeHtml(approval.id)}">Outreach draft</label>
        <textarea id="draft-${escapeHtml(approval.id)}" class="approval-draft" rows="5" ${terminal || !editToken ? "readonly" : ""}>${escapeHtml(approval.body || "")}</textarea>
        <div class="approval-actions">
          ${terminal ? '<span class="approval-closed">Decision recorded</span>' : !editToken ? '<span class="approval-closed">View only</span>' : `
            <button class="button-approve" data-decision="approved" type="button">Approve draft</button>
            <button class="button-edit" data-decision="edited" type="button">Save edit</button>
            <button class="button-reject" data-decision="rejected" type="button">Reject</button>`}
        </div>
        ${approval.decision === "approved" ? '<p class="no-send-note">Ready for a person to send. Partner outreach is not sent by the app.</p>' : ""}
      </article>`;
    }).join("")
    : emptyState("No drafts need approval.");
  requestAnimationFrame(() => {
    document.querySelectorAll(".approval-draft").forEach((textarea) => {
      textarea.style.height = "auto";
      textarea.style.height = `${textarea.scrollHeight}px`;
    });
  });
}

function renderRunbook(items = []) {
  document.querySelector("#runbook-list").innerHTML = items.length
    ? items.map((item, index) => `<article class="runbook-item"><span class="runbook-step">${String(index + 1).padStart(2, "0")}</span><div><span>${escapeHtml(item.phase)}</span><p>${escapeHtml(item.action)}</p></div></article>`).join("")
    : emptyState("Runbook steps will appear here.");
}

function renderFailures(items = []) {
  document.querySelector("#failure-list").innerHTML = items.length
    ? items.map((item) => `<article class="failure-item"><span class="failure-mark">↗</span><div><h4>${escapeHtml(item.failure)}</h4><p>${escapeHtml(item.agent_response)}</p></div></article>`).join("")
    : emptyState("No failure guidance returned.");
}

function renderAudit(audit = []) {
  document.querySelector("#audit-count").textContent = countLabel(audit.length, "entry", "entries");
  document.querySelector("#audit-list").innerHTML = audit.length
    ? [...audit].reverse().map((entry) => `<article class="audit-item"><span class="audit-dot ${statusClass(entry.action)}"></span><div><strong>${escapeHtml(entry.action)} · ${escapeHtml(entry.title || entry.item_id)}</strong><p>${escapeHtml(entry.note || "Decision recorded; no outreach was sent.")}</p></div><time>${escapeHtml(formatDateTime(entry.at))}</time></article>`).join("")
    : emptyState("Human decisions will appear here. No actions have been taken.");
}

function renderPlan(plan, options = {}) {
  currentPlan = plan;
  if (plan.edit_token) rememberEditToken(plan.id, plan.edit_token);
  else {
    currentEditPlanId = plan.id;
    currentEditToken = getEditToken(plan.id);
  }
  cachePlan(plan);
  results.classList.remove("hidden");
  renderWarnings(plan.warnings || []);
  document.querySelector("#result-title").textContent = `${plan.input.city} event plan`;
  document.querySelector("#result-subtitle").textContent = `${plan.input.theme} · ${plan.input.attendees} expected attendees`;
  const planLink = document.querySelector("#plan-id");
  planLink.textContent = `Saved plan · ${plan.id}`;
  planLink.href = `/plan/${encodeURIComponent(plan.id)}`;
  const restoreNote = document.querySelector("#restore-note");
  restoreNote.textContent = options.restored
    ? "Restored copy from this device — decisions are unavailable because the server no longer has this plan."
    : "Restored from this device.";
  restoreNote.classList.toggle("hidden", !options.restored);
  document.querySelector("#sample-note").classList.toggle("hidden", !options.sample && !plan.sample_from_saved_run);
  document.querySelector("#concept-title").textContent = plan.input.theme;
  document.querySelector("#concept-text").textContent = plan.summary.concept;
  document.querySelector("#next-step").textContent = plan.summary.recommended_next_step;
  renderTrace(plan.agent_trace);
  renderHealth(plan.source_health);
  renderEvents(plan.events, plan.partner_format_history || []);
  renderVenues(plan.venues);
  renderPartners(plan.partners);
  renderResources(plan.resources);
  renderApprovals(plan.approvals, options);
  renderRunbook(plan.runbook);
  renderFailures(plan.failure_playbook);
  renderAudit(plan.audit);
}

async function loadPlanFromPath() {
  const match = window.location.pathname.match(/^\/plan\/([^/]+)\/?$/);
  if (!match) return;
  const planId = decodeURIComponent(match[1]);
  const params = new URLSearchParams(window.location.search);
  const token = params.get("t");
  if (token) {
    rememberEditToken(planId, token);
    params.delete("t");
    const query = params.toString();
    window.history.replaceState(null, "", `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`);
  }
  try {
    const response = await fetch(`/api/plan/${encodeURIComponent(planId)}`);
    if (response.ok) {
      renderPlan(await response.json());
      return;
    }
    if (response.status === 404) {
      const saved = localStorage.getItem(cachedPlanKey(planId));
      if (saved) {
        const plan = JSON.parse(saved);
        if (plan.id === planId) {
          renderPlan(plan, { restored: true });
          return;
        }
      }
      showNotice("This saved plan is no longer available on the server or this device.", true);
      return;
    }
    const data = await response.json();
    throw new Error(data.error || "Could not load this saved plan.");
  } catch (error) {
    showNotice(error.message || "Could not load this saved plan.", true);
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  runButton.disabled = true;
  runButton.classList.add("is-loading");
  runButton.querySelector("span:first-child").textContent = "Researching your event…";
  notice.classList.add("hidden");
  const payload = Object.fromEntries(new FormData(form).entries());
  for (const field of ["city", "theme", "companies"]) payload[field] = payload[field].trim();
  payload.attendees = payload.attendees === "" ? "" : Number(payload.attendees);
  try {
    const response = await fetch("/api/plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not create a plan.");
    renderPlan(data);
    results.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    showNotice(error.message || "The agent could not reach the server.", true);
  } finally {
    runButton.disabled = false;
    runButton.classList.remove("is-loading");
    runButton.querySelector("span:first-child").textContent = "Build my event plan";
  }
});

document.querySelectorAll(".example-chip").forEach((button) => {
  button.addEventListener("click", () => {
    form.elements.namedItem("city").value = "Vancouver";
    form.elements.namedItem("theme").value = button.dataset.theme;
    form.elements.namedItem("companies").value = button.dataset.companies;
    form.elements.namedItem("attendees").value = button.dataset.attendees;
  });
});

document.querySelector("#approval-list").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-decision]");
  if (!button || !currentPlan) return;
  const editToken = getEditToken(currentPlan.id);
  if (!editToken) {
    showNotice("View-only link — open from the organizer's device to approve.", true);
    return;
  }
  const card = button.closest("[data-approval-id]");
  const itemId = card.dataset.approvalId;
  const decision = button.dataset.decision;
  const body = card.querySelector("textarea").value;
  button.disabled = true;
  try {
    const response = await fetch("/api/decision", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ plan_id: currentPlan.id, item_id: itemId, decision, body, edit_token: editToken }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not record that decision.");
    const planResponse = await fetch(`/api/plan/${encodeURIComponent(currentPlan.id)}`);
    if (!planResponse.ok) throw new Error("Decision saved, but the updated audit log could not be loaded.");
    renderPlan(await planResponse.json());
    showNotice(decision === "approved" ? "Approved — ready for a person to send. No outreach was sent." : "Decision recorded. No outreach was sent.");
  } catch (error) {
    showNotice(error.message || "Could not record the decision.", true);
    button.disabled = false;
  }
});

document.querySelector("#approval-list").addEventListener("input", (event) => {
  const textarea = event.target.closest(".approval-draft");
  if (!textarea) return;
  textarea.style.height = "auto";
  textarea.style.height = `${textarea.scrollHeight}px`;
});

document.querySelectorAll("[data-scroll-to-form]").forEach((button) => {
  button.addEventListener("click", () => {
    if (button.dataset.scrollToForm === "edit" && currentPlan) {
      const input = currentPlan.input || {};
      form.elements.namedItem("city").value = input.city || "";
      form.elements.namedItem("theme").value = input.theme || "";
      form.elements.namedItem("companies").value = Array.isArray(input.companies)
        ? input.companies.join(", ")
        : input.companies || "";
      form.elements.namedItem("attendees").value = input.attendees || "";
    }
    form.scrollIntoView({ behavior: "smooth", block: "start" });
  });
});

document.querySelector("#sample-plan-button").addEventListener("click", async () => {
  const button = document.querySelector("#sample-plan-button");
  button.disabled = true;
  try {
    const response = await fetch("/static/sample-plan.json", { cache: "force-cache" });
    if (!response.ok) throw new Error("The saved sample plan could not be loaded.");
    const plan = await response.json();
    renderPlan({ ...plan, sample_from_saved_run: true }, { sample: true });
    results.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    showNotice(error.message || "The saved sample plan could not be loaded.", true);
  } finally {
    button.disabled = false;
  }
});

const traceDetails = document.querySelector("#trace-details");
const traceBreakpoint = window.matchMedia("(max-width: 719px)");
const setTraceDefault = () => { traceDetails.open = !traceBreakpoint.matches; };
setTraceDefault();
traceBreakpoint.addEventListener("change", setTraceDefault);

loadPlanFromPath();
