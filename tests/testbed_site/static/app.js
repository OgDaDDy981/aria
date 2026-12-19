(() => {
  const $ = (s) => document.querySelector(s);
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const state = {
    route: window.location.pathname || "/",
    q: "",
    category: "All",
    maxPrice: 600,
    inStock: false,
    sort: "featured",
    page: 1,
    catalogItems: [],
    activeQuickProd: null,
    activeVariant: "",
    activeQty: 1,
    cart: { items: [], count: 0, promo_code: "", subtotal: 0, discount: 0, total: 0 },
    mediaList: [],
    activeMedia: null,
    activeTicketId: null,
  };

  function toast(msg, kind = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $("#toast-stack").appendChild(el);
    setTimeout(() => el.remove(), 3400);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  function navigate(route, push = true) {
    const norm = ["/orders", "/support", "/media", "/team"].includes(route) ? route : "/";
    state.route = norm;
    if (push && window.location.pathname !== norm) {
      history.pushState({ route: norm }, "", norm);
    }
    document.querySelectorAll(".nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.route === norm);
    });
    const map = { "/": "#view-catalog", "/orders": "#view-orders", "/support": "#view-support", "/media": "#view-media", "/team": "#view-team" };
    document.querySelectorAll(".page-view").forEach((sec) => sec.classList.add("hidden"));
    $(map[norm]).classList.remove("hidden");
    if (norm === "/") loadCatalog();
    if (norm === "/orders") loadOrders();
    if (norm === "/support") loadTickets();
    if (norm === "/media") loadMedia();
    if (norm === "/team") loadTeam();
  }

  window.addEventListener("popstate", () => navigate(window.location.pathname, false));

  // ── Storefront Catalog ────────────────────────────────────────────────────
  let searchTimer = null;
  async function loadCatalog() {
    const grid = $("#product-grid");
    grid.innerHTML = `<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>`;
    const qs = new URLSearchParams({
      q: state.q,
      category: state.category,
      max_price: String(state.maxPrice),
      in_stock: state.inStock ? "1" : "0",
      sort: state.sort,
      page: String(state.page),
      per_page: "6",
    });
    try {
      const data = await api(`/api/catalog?${qs.toString()}`);
      state.catalogItems = data.items || [];
      renderCategoryChips(data.categories || []);
      renderProducts(state.catalogItems);
      renderPagination(data.page, data.total_pages, data.total);
    } catch (e) {
      grid.innerHTML = `<div class="error-box">${esc(e.message)}</div>`;
    }
  }

  function renderCategoryChips(cats) {
    $("#category-chips").innerHTML = cats
      .map((c) => `<button type="button" class="chip ${c === state.category ? "active" : ""}" data-cat="${esc(c)}">${esc(c)}</button>`)
      .join("");
    $("#category-chips").querySelectorAll(".chip").forEach((btn) => {
      btn.onclick = () => { state.category = btn.dataset.cat; state.page = 1; loadCatalog(); };
    });
  }

  function renderProducts(items) {
    const grid = $("#product-grid");
    if (!items.length) {
      grid.innerHTML = `<div class="panel-card" style="grid-column:1/-1;text-align:center;">No products match these filters.</div>`;
      return;
    }
    grid.innerHTML = items
      .map((p) => {
        const stockClass = p.stock <= 0 ? "bad" : p.stock <= 3 ? "warn" : "ok";
        const stockTxt = p.stock <= 0 ? "Out of stock" : `${p.stock} in stock`;
        return `
        <article class="product-card" data-pid="${esc(p.id)}">
          <div>
            <div class="card-top">
              <span class="cat-tag">${esc(p.category)} • ${esc(p.sku)}</span>
              <span class="status-pill ${stockClass}">${esc(stockTxt)}</span>
            </div>
            <h2 class="product-title">${esc(p.name)}</h2>
            <p class="product-desc">${esc(p.summary)}</p>
          </div>
          <div>
            <div class="price-row">
              <span class="price">$${Number(p.price).toFixed(2)}</span>
              <span class="rating">${p.rating} ★ (${p.reviews})</span>
            </div>
            <button type="button" class="btn btn-primary qv-open" data-pid="${esc(p.id)}" style="width:100%;margin-top:10px;" ${p.stock <= 0 ? "disabled" : ""}>
              ${p.stock <= 0 ? "Unavailable" : "Configure & Add"}
            </button>
          </div>
        </article>`;
      })
      .join("");
    grid.querySelectorAll(".qv-open").forEach((b) => {
      b.onclick = () => openQuickView(b.dataset.pid);
    });
  }

  function renderPagination(page, totalPages, total) {
    $("#catalog-count").textContent = `Showing ${state.catalogItems.length} of ${total} product(s)`;
    $("#catalog-pagination").innerHTML = `
      <button id="pg-prev" type="button" class="btn btn-ghost" ${page <= 1 ? "disabled" : ""}>Previous</button>
      <span style="color:var(--text-muted);font-size:0.9rem;">Page ${page} of ${totalPages}</span>
      <button id="pg-next" type="button" class="btn btn-ghost" ${page >= totalPages ? "disabled" : ""}>Next</button>`;
    $("#pg-prev").onclick = () => { if (state.page > 1) { state.page--; loadCatalog(); } };
    $("#pg-next").onclick = () => { if (state.page < totalPages) { state.page++; loadCatalog(); } };
  }

  // ── Quick View Modal ──────────────────────────────────────────────────────
  function openQuickView(pid) {
    const p = state.catalogItems.find((x) => x.id === pid);
    if (!p) return;
    state.activeQuickProd = p;
    state.activeVariant = "";
    state.activeQty = 1;
    $("#qv-title").textContent = p.name;
    $("#qv-summary").textContent = p.summary;
    $("#qv-price").textContent = `$${Number(p.price).toFixed(2)}`;
    $("#qv-qty-val").textContent = "1";
    $("#qv-error").classList.add("hidden");
    $("#qv-specs").innerHTML = Object.entries(p.specs || {})
      .map(([k, v]) => `<div><strong style="color:var(--text-muted);">${esc(k)}:</strong> ${esc(v)}</div>`)
      .join("");
    $("#qv-variants").innerHTML = (p.variants || [])
      .map((v) => `<button type="button" class="variant-pill" data-var="${esc(v)}">${esc(v)}</button>`)
      .join("");
    const addBtn = $("#btn-qv-add");
    addBtn.disabled = true;
    addBtn.textContent = "Select a variant first";
    $("#qv-variants").querySelectorAll(".variant-pill").forEach((vp) => {
      vp.onclick = () => {
        state.activeVariant = vp.dataset.var;
        $("#qv-variants").querySelectorAll(".variant-pill").forEach((el) => el.classList.toggle("selected", el === vp));
        addBtn.disabled = false;
        addBtn.textContent = `Add ${state.activeQty} to Cart`;
      };
    });
    $("#modal-product-wrap").classList.remove("hidden");
  }

  $("#qv-qty-minus").onclick = () => {
    if (state.activeQty > 1) state.activeQty--;
    $("#qv-qty-val").textContent = String(state.activeQty);
    if (state.activeVariant) $("#btn-qv-add").textContent = `Add ${state.activeQty} to Cart`;
  };
  $("#qv-qty-plus").onclick = () => {
    const maxS = state.activeQuickProd ? state.activeQuickProd.stock : 1;
    if (state.activeQty < maxS) state.activeQty++;
    $("#qv-qty-val").textContent = String(state.activeQty);
    if (state.activeVariant) $("#btn-qv-add").textContent = `Add ${state.activeQty} to Cart`;
  };
  $("#btn-close-qv").onclick = () => $("#modal-product-wrap").classList.add("hidden");
  $("#btn-qv-add").onclick = async () => {
    if (!state.activeQuickProd || !state.activeVariant) return;
    try {
      const r = await api("/api/cart/add", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ product_id: state.activeQuickProd.id, variant: state.activeVariant, qty: state.activeQty }),
      });
      syncCart(r.cart);
      $("#modal-product-wrap").classList.add("hidden");
      toast(`Added ${state.activeQuickProd.name} (${state.activeVariant}) to cart`);
    } catch (e) {
      $("#qv-error").textContent = e.message;
      $("#qv-error").classList.remove("hidden");
    }
  };

  // ── Cart & Checkout ───────────────────────────────────────────────────────
  function syncCart(c) {
    state.cart = c;
    $("#cart-badge").textContent = String(c.count || 0);
    $("#cart-subtotal").textContent = `$${Number(c.subtotal || 0).toFixed(2)}`;
    $("#cart-discount").textContent = `-$${Number(c.discount || 0).toFixed(2)}`;
    $("#cart-total").textContent = `$${Number(c.total || 0).toFixed(2)}`;
    if (c.promo_code && !$("#promo-input").value) $("#promo-input").value = c.promo_code;
    $("#btn-open-checkout").disabled = !(c.items && c.items.length);

    const list = $("#cart-items");
    if (!c.items || !c.items.length) {
      list.innerHTML = `<div class="panel-card" style="text-align:center;color:var(--text-muted);">Your cart is empty.</div>`;
      return;
    }
    list.innerHTML = c.items
      .map(
        (it) => `
      <div class="panel-card" style="padding:12px;">
        <div style="display:flex;justify-content:space-between;gap:8px;">
          <strong>${esc(it.name)}</strong>
          <span>$${(it.unit_price * it.qty).toFixed(2)}</span>
        </div>
        <small style="color:var(--text-muted);">${esc(it.variant)} • $${Number(it.unit_price).toFixed(2)} each</small>
        <div style="display:flex;justify-content:space-between;align-items:center;margin-top:8px;">
          <div style="display:flex;gap:6px;align-items:center;">
            <button type="button" class="btn btn-ghost cart-dec" data-pid="${esc(it.product_id)}" data-var="${esc(it.variant)}" data-qty="${it.qty}" style="padding:3px 9px;">-</button>
            <span>${it.qty}</span>
            <button type="button" class="btn btn-ghost cart-inc" data-pid="${esc(it.product_id)}" data-var="${esc(it.variant)}" data-qty="${it.qty}" style="padding:3px 9px;">+</button>
          </div>
          <button type="button" class="btn btn-danger cart-rem" data-pid="${esc(it.product_id)}" data-var="${esc(it.variant)}" style="padding:3px 9px;font-size:0.8rem;">Remove</button>
        </div>
      </div>`
      )
      .join("");
    list.querySelectorAll(".cart-dec").forEach((b) => (b.onclick = () => updateCartQty(b.dataset.pid, b.dataset.var, Number(b.dataset.qty) - 1)));
    list.querySelectorAll(".cart-inc").forEach((b) => (b.onclick = () => updateCartQty(b.dataset.pid, b.dataset.var, Number(b.dataset.qty) + 1)));
    list.querySelectorAll(".cart-rem").forEach((b) => (b.onclick = () => updateCartQty(b.dataset.pid, b.dataset.var, 0)));
  }

  async function updateCartQty(pid, variant, qty) {
    const r = await api("/api/cart/update", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ product_id: pid, variant, qty }),
    });
    syncCart(r.cart);
  }

  $("#btn-cart").onclick = async () => {
    syncCart(await api("/api/cart"));
    $("#cart-drawer-wrap").classList.remove("hidden");
  };
  $("#btn-close-cart").onclick = () => $("#cart-drawer-wrap").classList.add("hidden");
  $("#btn-apply-promo").onclick = async () => {
    $("#promo-error").classList.add("hidden");
    try {
      const r = await api("/api/cart/promo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: $("#promo-input").value }),
      });
      syncCart(r.cart);
      toast(r.message);
    } catch (e) {
      $("#promo-error").textContent = e.message;
      $("#promo-error").classList.remove("hidden");
    }
  };

  $("#btn-open-checkout").onclick = () => {
    $("#cart-drawer-wrap").classList.add("hidden");
    $("#chk-step-1").classList.remove("hidden");
    $("#chk-step-2").classList.add("hidden");
    $("#chk-title").textContent = "Checkout — Step 1: Shipping";
    $("#chk-err-1").classList.add("hidden");
    $("#modal-checkout-wrap").classList.remove("hidden");
  };
  $("#btn-close-checkout").onclick = () => $("#modal-checkout-wrap").classList.add("hidden");
  $("#btn-chk-next").onclick = () => {
    const name = $("#chk-name").value.trim();
    const email = $("#chk-email").value.trim();
    const addr = $("#chk-addr").value.trim();
    if (name.length < 2 || !email.includes("@") || addr.length < 6) {
      $("#chk-err-1").textContent = "Enter valid Full Name, Email, and Shipping Address (>= 6 chars).";
      $("#chk-err-1").classList.remove("hidden");
      return;
    }
    $("#chk-err-1").classList.add("hidden");
    const method = $("#chk-method").value;
    const shipCost = method === "express" ? 18.0 : 0.0;
    const finalTot = Number(state.cart.total || 0) + shipCost;
    $("#chk-title").textContent = "Checkout — Step 2: Confirm Order";
    $("#chk-review-box").innerHTML = `
      <div><strong>Ship To:</strong> ${esc(name)} (${esc(email)})</div>
      <div><strong>Address:</strong> ${esc(addr)}</div>
      <div><strong>Delivery:</strong> ${method === "express" ? "Express ($18.00)" : "Standard (Free)"}</div>
      <div style="margin-top:8px;"><strong>Final Total: $${finalTot.toFixed(2)}</strong></div>`;
    $("#chk-step-1").classList.add("hidden");
    $("#chk-step-2").classList.remove("hidden");
  };
  $("#btn-chk-back").onclick = () => {
    $("#chk-step-2").classList.add("hidden");
    $("#chk-step-1").classList.remove("hidden");
    $("#chk-title").textContent = "Checkout — Step 1: Shipping";
  };
  $("#btn-chk-place").onclick = async () => {
    $("#btn-chk-place").disabled = true;
    try {
      const r = await api("/api/checkout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          customer_name: $("#chk-name").value.trim(),
          email: $("#chk-email").value.trim(),
          shipping_address: $("#chk-addr").value.trim(),
          shipping_method: $("#chk-method").value,
        }),
      });
      syncCart(r.cart);
      $("#modal-checkout-wrap").classList.add("hidden");
      toast(`Order ${r.order.id} placed ($${Number(r.order.total).toFixed(2)})`);
      loadNotifications();
      navigate("/orders");
    } catch (e) {
      $("#chk-err-2").textContent = e.message;
      $("#chk-err-2").classList.remove("hidden");
    } finally {
      $("#btn-chk-place").disabled = false;
    }
  };

  // ── Orders ────────────────────────────────────────────────────────────────
  async function loadOrders() {
    const r = await api("/api/orders");
    const orders = r.orders || [];
    $("#orders-tbody").innerHTML = orders
      .map((o) => {
        const cls = o.status === "Delivered" ? "ok" : o.status === "Cancelled" ? "bad" : "warn";
        const itemSummary = (o.items || []).map((i) => `${i.qty}x ${i.name} (${i.variant})`).join(", ");
        return `
        <tr>
          <td><strong>${esc(o.id)}</strong></td>
          <td>${esc(o.created_at)}</td>
          <td>${esc(itemSummary)}</td>
          <td>${esc(o.shipping_method)}${o.promo_code ? ` • ${esc(o.promo_code)}` : ""}</td>
          <td><strong>$${Number(o.total).toFixed(2)}</strong></td>
          <td><span class="status-pill ${cls}">${esc(o.status)}</span></td>
          <td>${o.status === "Pending" ? `<button type="button" class="btn btn-danger ord-cancel" data-oid="${esc(o.id)}" style="padding:4px 10px;font-size:0.82rem;">Cancel Order</button>` : "-"}</td>
        </tr>`;
      })
      .join("");
    $("#orders-tbody").querySelectorAll(".ord-cancel").forEach((b) => {
      b.onclick = () =>
        openConfirm("Cancel Order", `Are you sure you want to cancel ${b.dataset.oid}?`, async () => {
          await api(`/api/orders/${b.dataset.oid}/cancel`, { method: "POST" });
          toast(`Order ${b.dataset.oid} cancelled`);
          loadOrders();
        });
    });
  }
  $("#btn-refresh-orders").onclick = loadOrders;

  // ── Support Tickets ───────────────────────────────────────────────────────
  async function loadTickets() {
    const qs = new URLSearchParams({
      status: $("#ticket-status-filter").value,
      priority: $("#ticket-priority-filter").value,
      q: $("#ticket-search").value.trim(),
    });
    const r = await api(`/api/tickets?${qs.toString()}`);
    $("#tickets-tbody").innerHTML = (r.tickets || [])
      .map((t) => {
        const cls = t.status === "Resolved" ? "ok" : t.status === "Open" ? "bad" : "warn";
        return `
        <tr>
          <td><strong>${esc(t.id)}</strong></td>
          <td>${esc(t.subject)}</td>
          <td>${esc(t.category)}</td>
          <td>${esc(t.priority)}</td>
          <td><span class="status-pill ${cls}">${esc(t.status)}</span></td>
          <td>${esc(t.order_id || "-")}</td>
          <td><button type="button" class="btn btn-ghost tkt-view" data-tid="${esc(t.id)}" style="padding:4px 10px;font-size:0.82rem;">Inspect / Reply</button></td>
        </tr>`;
      })
      .join("") || `<tr><td colspan="7" style="text-align:center;color:var(--text-muted);">No matching tickets.</td></tr>`;
    $("#tickets-tbody").querySelectorAll(".tkt-view").forEach((b) => {
      b.onclick = () => openTicketDetail(b.dataset.tid, r.tickets || []);
    });
  }

  function openTicketDetail(tid, cached) {
    const t = cached.find((x) => x.id === tid);
    if (!t) return;
    state.activeTicketId = t.id;
    $("#td-title").textContent = `${t.id}: ${t.subject} (${t.status})`;
    $("#td-desc").textContent = t.description;
    $("#td-replies").innerHTML = (t.replies || []).map((rep) => `<div class="panel-card" style="padding:9px;background:var(--bg-input);"><strong>${esc(rep.author)}</strong> <small style="color:var(--text-muted);">${esc(rep.time)}</small><div>${esc(rep.text)}</div></div>`).join("") || `<small style="color:var(--text-muted);">No replies yet.</small>`;
    $("#btn-td-resolve").disabled = t.status === "Resolved";
    $("#modal-ticket-detail-wrap").classList.remove("hidden");
  }
  $("#btn-close-td").onclick = () => $("#modal-ticket-detail-wrap").classList.add("hidden");
  $("#btn-td-send").onclick = async () => {
    const txt = $("#td-reply-input").value.trim();
    if (!txt || !state.activeTicketId) return;
    const r = await api(`/api/tickets/${state.activeTicketId}/reply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: txt }),
    });
    $("#td-reply-input").value = "";
    openTicketDetail(state.activeTicketId, [r.ticket]);
    loadTickets();
    toast("Reply posted");
  };
  $("#btn-td-resolve").onclick = async () => {
    if (!state.activeTicketId) return;
    await api(`/api/tickets/${state.activeTicketId}/resolve`, { method: "POST" });
    $("#modal-ticket-detail-wrap").classList.add("hidden");
    toast(`Resolved ${state.activeTicketId}`);
    loadTickets();
  };

  $("#btn-open-new-ticket").onclick = async () => {
    const oRes = await api("/api/orders");
    $("#tkt-order").innerHTML = `<option value="">No related order</option>` + (oRes.orders || []).map((o) => `<option value="${esc(o.id)}">${esc(o.id)} (${esc(o.status)}, $${Number(o.total).toFixed(2)})</option>`).join("");
    $("#tkt-err").classList.add("hidden");
    $("#modal-ticket-wrap").classList.remove("hidden");
  };
  $("#btn-close-ticket-modal").onclick = () => $("#modal-ticket-wrap").classList.add("hidden");
  $("#btn-submit-ticket").onclick = async () => {
    $("#tkt-err").classList.add("hidden");
    try {
      const r = await api("/api/tickets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          subject: $("#tkt-subject").value,
          category: $("#tkt-cat").value,
          priority: $("#tkt-prio").value,
          order_id: $("#tkt-order").value,
          description: $("#tkt-desc").value,
        }),
      });
      $("#tkt-subject").value = "";
      $("#tkt-desc").value = "";
      $("#modal-ticket-wrap").classList.add("hidden");
      toast(`Created ticket ${r.ticket.id}`);
      loadTickets();
    } catch (e) {
      $("#tkt-err").textContent = e.message;
      $("#tkt-err").classList.remove("hidden");
    }
  };
  $("#ticket-status-filter").onchange = loadTickets;
  $("#ticket-priority-filter").onchange = loadTickets;
  $("#ticket-search").oninput = () => loadTickets();

  // ── Media Hub ─────────────────────────────────────────────────────────────
  async function loadMedia() {
    const q = $("#media-search").value.trim();
    const r = await api(`/api/media?q=${encodeURIComponent(q)}`);
    state.mediaList = r.media || [];
    $("#media-playlist").innerHTML = state.mediaList
      .map(
        (m) => `
      <div class="panel-card" style="padding:12px;">
        <div style="display:flex;justify-content:space-between;">
          <span class="cat-tag">${esc(m.category)}</span>
          <small style="color:var(--text-muted);">${esc(m.duration_label)}</small>
        </div>
        <strong style="display:block;margin:4px 0;">${esc(m.title)}</strong>
        <small style="color:var(--text-muted);display:block;margin-bottom:8px;">${esc(m.description)}</small>
        <button type="button" class="btn btn-primary med-select" data-mid="${esc(m.id)}" style="width:100%;padding:6px 10px;">Load Video</button>
      </div>`
      )
      .join("");
    $("#media-playlist").querySelectorAll(".med-select").forEach((b) => {
      b.onclick = () => selectMedia(b.dataset.mid, false);
    });
    if (!state.activeMedia && state.mediaList.length) selectMedia(state.mediaList[0].id, false);
  }

  function selectMedia(mid, autoplay = false) {
    const m = state.mediaList.find((x) => x.id === mid);
    if (!m) return;
    state.activeMedia = m;
    const vid = $("#hub-video");
    if (!vid.getAttribute("src") || !vid.getAttribute("src").endsWith(m.video_url)) {
      vid.src = m.video_url;
      vid.load();
    }
    $("#media-active-title").textContent = m.title;
    $("#media-active-meta").textContent = `${m.category} • ${m.duration_label} • ${m.views} views`;
    $("#media-like-count").textContent = String(m.likes);
    $("#media-transcript-box").textContent = m.transcript;
    $("#media-chapters").innerHTML = (m.chapters || [])
      .map((ch) => `<button type="button" class="btn btn-ghost med-chap" data-time="${ch.time}" style="padding:5px 10px;font-size:0.82rem;">${esc(ch.label)}</button>`)
      .join("");
    $("#media-chapters").querySelectorAll(".med-chap").forEach((b) => {
      b.onclick = () => {
        vid.currentTime = Number(b.dataset.time || 0);
        vid.play().catch(() => {});
        syncPlayBtn();
      };
    });
    if (autoplay) vid.play().catch(() => {});
    syncPlayBtn();
  }

  function syncPlayBtn() {
    const vid = $("#hub-video");
    $("#btn-video-toggle").textContent = vid.paused ? "Play Video" : "Pause Video";
  }
  $("#btn-video-toggle").onclick = () => {
    const vid = $("#hub-video");
    if (vid.paused) vid.play().catch(() => {});
    else vid.pause();
    syncPlayBtn();
  };
  $("#hub-video").addEventListener("play", syncPlayBtn);
  $("#hub-video").addEventListener("pause", syncPlayBtn);
  $("#video-speed").onchange = (e) => { $("#hub-video").playbackRate = Number(e.target.value || 1); };
  $("#btn-transcript-toggle").onclick = () => $("#media-transcript-box").classList.toggle("hidden");
  $("#btn-video-like").onclick = async () => {
    if (!state.activeMedia) return;
    const r = await api(`/api/media/${state.activeMedia.id}/like`, { method: "POST" });
    state.activeMedia = r.media;
    $("#media-like-count").textContent = String(r.media.likes);
    toast("Upvoted video");
  };
  $("#media-search").oninput = () => loadMedia();

  // ── Team Admin ────────────────────────────────────────────────────────────
  async function loadTeam() {
    const r = await api("/api/team");
    $("#team-tbody").innerHTML = (r.members || [])
      .map(
        (m) => `
      <tr>
        <td><strong>${esc(m.name)}</strong></td>
        <td>${esc(m.email)}</td>
        <td>${esc(m.department)}</td>
        <td>
          <select class="select tm-role" data-uid="${esc(m.id)}" aria-label="Role for ${esc(m.name)}" style="width:auto;padding:5px 8px;">
            <option value="Viewer" ${m.role === "Viewer" ? "selected" : ""}>Viewer</option>
            <option value="Editor" ${m.role === "Editor" ? "selected" : ""}>Editor</option>
            <option value="Admin" ${m.role === "Admin" ? "selected" : ""}>Admin</option>
          </select>
        </td>
        <td><span class="status-pill ${m.active ? "ok" : "bad"}">${m.active ? "Active" : "Suspended"}</span></td>
        <td><button type="button" class="btn btn-ghost tm-toggle" data-uid="${esc(m.id)}" data-active="${m.active}" data-name="${esc(m.name)}" style="padding:4px 10px;font-size:0.82rem;">${m.active ? "Suspend" : "Activate"}</button></td>
      </tr>`
      )
      .join("");
    $("#team-tbody").querySelectorAll(".tm-role").forEach((sel) => {
      sel.onchange = async () => {
        await api(`/api/team/${sel.dataset.uid}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ role: sel.value }),
        });
        toast(`Updated role to ${sel.value}`);
      };
    });
    $("#team-tbody").querySelectorAll(".tm-toggle").forEach((btn) => {
      btn.onclick = () => {
        const nextActive = btn.dataset.active !== "true";
        openConfirm("Update Member Status", `${nextActive ? "Activate" : "Suspend"} ${btn.dataset.name}?`, async () => {
          await api(`/api/team/${btn.dataset.uid}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ active: nextActive }),
          });
          toast(`${btn.dataset.name} marked ${nextActive ? "Active" : "Suspended"}`);
          loadTeam();
        });
      };
    });
  }

  $("#btn-open-invite").onclick = () => {
    $("#inv-err").classList.add("hidden");
    $("#modal-invite-wrap").classList.remove("hidden");
  };
  $("#btn-close-invite").onclick = () => $("#modal-invite-wrap").classList.add("hidden");
  $("#btn-submit-invite").onclick = async () => {
    $("#inv-err").classList.add("hidden");
    try {
      const r = await api("/api/team", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: $("#inv-name").value,
          email: $("#inv-email").value,
          department: $("#inv-dept").value,
          role: $("#inv-role").value,
        }),
      });
      $("#inv-name").value = "";
      $("#inv-email").value = "";
      $("#modal-invite-wrap").classList.add("hidden");
      toast(`Invited ${r.member.name}`);
      loadTeam();
    } catch (e) {
      $("#inv-err").textContent = e.message;
      $("#inv-err").classList.remove("hidden");
    }
  };

  // ── Shared Confirm / Notifications / Banner / Controls ───────────────────
  function openConfirm(title, msg, onOk) {
    $("#conf-title").textContent = title;
    $("#conf-msg").textContent = msg;
    $("#modal-confirm-wrap").classList.remove("hidden");
    $("#btn-conf-cancel").onclick = () => $("#modal-confirm-wrap").classList.add("hidden");
    $("#btn-conf-ok").onclick = async () => {
      $("#modal-confirm-wrap").classList.add("hidden");
      await onOk();
    };
  }

  async function loadNotifications() {
    const r = await api("/api/notifications");
    $("#notif-badge").textContent = String(r.unread_count || 0);
    $("#notif-items").innerHTML = (r.notifications || [])
      .map((n) => `<div style="padding:7px 0;border-bottom:1px solid var(--border);font-size:0.84rem;opacity:${n.read ? 0.55 : 1};"><div>${esc(n.title)}</div><small style="color:var(--text-muted);">${esc(n.time)}</small></div>`)
      .join("");
  }
  $("#btn-notifs").onclick = async () => {
    await loadNotifications();
    $("#notif-menu").classList.toggle("hidden");
  };
  $("#btn-read-all-notifs").onclick = async () => {
    await api("/api/notifications/read_all", { method: "POST" });
    await loadNotifications();
    toast("All alerts marked read");
  };

  $("#btn-cookie-dismiss").onclick = () => $("#cookie-banner").classList.add("hidden");
  $("#btn-cookie-accept").onclick = () => $("#cookie-banner").classList.add("hidden");

  document.querySelectorAll(".nav-btn").forEach((b) => {
    b.onclick = () => navigate(b.dataset.route);
  });

  $("#catalog-search").oninput = (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { state.q = e.target.value; state.page = 1; loadCatalog(); }, 180);
  };
  $("#price-slider").oninput = (e) => {
    state.maxPrice = Number(e.target.value || 600);
    $("#price-slider-val").textContent = `$${state.maxPrice}`;
    state.page = 1;
    loadCatalog();
  };
  $("#chk-in-stock").onchange = (e) => { state.inStock = e.target.checked; state.page = 1; loadCatalog(); };
  $("#catalog-sort").onchange = (e) => { state.sort = e.target.value; state.page = 1; loadCatalog(); };
  $("#btn-reset-filters").onclick = () => {
    state.q = ""; state.category = "All"; state.maxPrice = 600; state.inStock = false; state.sort = "featured"; state.page = 1;
    $("#catalog-search").value = ""; $("#price-slider").value = "600"; $("#price-slider-val").textContent = "$600";
    $("#chk-in-stock").checked = false; $("#catalog-sort").value = "featured";
    loadCatalog();
  };

  // Init
  loadNotifications();
  api("/api/cart").then(syncCart).catch(() => {});
  navigate(window.location.pathname, false);
})();
