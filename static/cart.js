// 쌀담 장바구니. 브라우저 저장소(localStorage)에 [{code, pack, qty}]로 담는다.
// 금액은 화면에 보여 주려고 계산하는 값이고, 실제 결제 금액은 주문할 때 서버가 다시 계산한다.
(function () {
  "use strict";

  var KEY = "ssaldam_cart";
  var PACKS = { basic: "기본 포장", gift: "선물 포장" };
  var SHIPPING_FEE = 3000;
  var FREE_SHIPPING_FROM = 40000;

  function won(n) {
    return n.toLocaleString("ko-KR") + "원";
  }

  // ---------- 저장소 ----------

  function load() {
    try {
      var raw = JSON.parse(localStorage.getItem(KEY) || "[]");
      if (!Array.isArray(raw)) return [];
      return raw.filter(function (i) {
        return i && typeof i.code === "string" && PACKS[i.pack] && Number.isInteger(i.qty) && i.qty > 0;
      });
    } catch (e) {
      return [];
    }
  }

  function save(items) {
    try {
      localStorage.setItem(KEY, JSON.stringify(items));
    } catch (e) {
      /* 저장소를 쓸 수 없는 브라우저에서는 담기지 않는다 */
    }
    showCount();
  }

  function countFor(items, code) {
    return items.reduce(function (sum, i) {
      return i.code === code ? sum + i.qty : sum;
    }, 0);
  }

  function showCount() {
    var total = load().reduce(function (sum, i) {
      return sum + i.qty;
    }, 0);
    document.querySelectorAll("[data-cart-count]").forEach(function (el) {
      el.textContent = total;
      el.classList.toggle("has-items", total > 0);
    });
  }

  function limitMessage(limit) {
    return limit + "개까지 살 수 있습니다";
  }

  // ---------- 상품 상세: 장바구니 담기 ----------

  function setupBuyBox(box) {
    var code = box.dataset.code;
    var limit = parseInt(box.dataset.limit, 10);
    var input = box.querySelector("#buy-qty");
    var msg = box.querySelector(".buy-msg");

    function say(text, isError, withLink) {
      msg.hidden = false;
      msg.textContent = text;
      msg.classList.toggle("is-error", !!isError);
      if (withLink) {
        var a = document.createElement("a");
        a.href = "/cart";
        a.textContent = "장바구니 보기";
        msg.append(" ", a);
      }
    }

    function readQty() {
      var raw = input.value.trim();
      return /^[0-9]+$/.test(raw) ? parseInt(raw, 10) : NaN;
    }

    box.querySelectorAll("[data-step]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var next = (readQty() || 1) + parseInt(btn.dataset.step, 10);
        if (next < 1) next = 1;
        if (next > limit) {
          next = limit;
          say(limitMessage(limit), true);
        } else {
          msg.hidden = true;
        }
        input.value = next;
      });
    });

    box.querySelector("[data-add]").addEventListener("click", function () {
      var qty = readQty();
      if (!qty || qty < 1) {
        say("수량을 1 이상의 숫자로 입력해 주세요.", true);
        return;
      }
      var items = load();
      var already = countFor(items, code);
      if (already + qty > limit) {
        var text = limitMessage(limit);
        if (already > 0) text += ". 장바구니에 이미 " + already + "개가 있습니다";
        say(text, true, already > 0);
        return;
      }
      var pack = box.querySelector('input[name="pack"]:checked').value;
      var line = items.find(function (i) {
        return i.code === code && i.pack === pack;
      });
      if (line) line.qty += qty;
      else items.push({ code: code, pack: pack, qty: qty });
      save(items);
      say("장바구니에 담았습니다.", false, true);
    });
  }

  // ---------- 장바구니 화면 ----------

  function setupCartPage(page) {
    var products = {};
    var notices = page.querySelector("[data-cart-notices]");
    var linesEl = page.querySelector("[data-cart-lines]");

    function notice(text) {
      var p = document.createElement("p");
      p.className = "form-alert";
      p.setAttribute("role", "status");
      p.textContent = text;
      notices.append(p);
    }

    // 살 수 없게 됐거나 삭제된 상품은 빼고, 살 수 있는 수량을 넘으면 줄인다.
    function tidy(items) {
      var kept = items.filter(function (i) {
        return products[i.code];
      });
      var removed = items.length - kept.length;
      if (removed > 0) {
        notice("주문할 수 없게 된 상품 " + removed + "개를 장바구니에서 뺐습니다.");
      }
      var used = {};
      var result = [];
      kept.forEach(function (i) {
        var p = products[i.code];
        var room = p.limit - (used[i.code] || 0);
        if (i.qty > room) {
          notice("‘" + p.name + "’ 상품은 " + limitMessage(p.limit) + ". 수량을 줄였습니다.");
          i.qty = room;
        }
        if (i.qty > 0) {
          used[i.code] = (used[i.code] || 0) + i.qty;
          result.push(i);
        }
      });
      return result;
    }

    function el(tag, className, text) {
      var node = document.createElement(tag);
      if (className) node.className = className;
      if (text !== undefined) node.textContent = text;
      return node;
    }

    function render() {
      var items = load();
      page.querySelector("[data-cart-loading]").hidden = true;
      page.querySelector("[data-cart-empty]").hidden = items.length > 0;
      page.querySelector("[data-cart-body]").hidden = items.length === 0;
      linesEl.replaceChildren();

      var subtotal = 0;
      items.forEach(function (item, index) {
        var p = products[item.code];
        subtotal += p.price * item.qty;

        var li = el("li", "cart-line");
        var img = el("img", "thumb");
        img.src = p.image_url;
        img.alt = "";
        img.width = 64;
        img.height = 48;

        var info = el("div", "line-info");
        var name = el("a", "line-name", p.name);
        name.href = p.url;
        info.append(name, el("p", "line-meta", p.volume_ml + "ml · " + PACKS[item.pack] + " · " + won(p.price)));

        var stepper = el("div", "stepper");
        var minus = el("button", "", "−");
        var plus = el("button", "", "+");
        var input = el("input");
        minus.type = plus.type = "button";
        minus.setAttribute("aria-label", p.name + " " + PACKS[item.pack] + " 수량 줄이기");
        plus.setAttribute("aria-label", p.name + " " + PACKS[item.pack] + " 수량 늘리기");
        input.type = "text";
        input.inputMode = "numeric";
        input.value = item.qty;
        input.setAttribute("aria-label", p.name + " " + PACKS[item.pack] + " 수량");
        stepper.append(minus, input, plus);

        var lineTotal = el("p", "line-total", won(p.price * item.qty));
        var remove = el("button", "line-remove", "삭제");
        remove.type = "button";
        remove.setAttribute("aria-label", p.name + " " + PACKS[item.pack] + " 삭제");
        var msg = el("p", "err line-msg");
        msg.hidden = true;

        function change(qty) {
          var current = load();
          var others = countFor(current, item.code) - current[index].qty;
          var room = p.limit - others;
          var warn = "";
          if (!Number.isInteger(qty) || qty < 1) qty = 1;
          if (qty > room) {
            qty = room;
            warn = limitMessage(p.limit);
          }
          current[index].qty = qty;
          save(current);
          render();
          if (warn) {
            var shown = linesEl.children[index].querySelector(".line-msg");
            shown.textContent = warn;
            shown.hidden = false;
          }
        }

        minus.addEventListener("click", function () { change(item.qty - 1); });
        plus.addEventListener("click", function () { change(item.qty + 1); });
        input.addEventListener("change", function () {
          var raw = input.value.trim();
          change(/^[0-9]+$/.test(raw) ? parseInt(raw, 10) : NaN);
        });
        remove.addEventListener("click", function () {
          var current = load();
          current.splice(index, 1);
          save(current);
          render();
        });

        li.append(img, info, stepper, lineTotal, remove, msg);
        linesEl.append(li);
      });

      var shipping = items.length === 0 || subtotal >= FREE_SHIPPING_FROM ? 0 : SHIPPING_FEE;
      page.querySelector("[data-subtotal]").textContent = won(subtotal);
      page.querySelector("[data-shipping]").textContent = shipping === 0 ? "무료" : won(shipping);
      page.querySelector("[data-total]").textContent = won(subtotal + shipping);

      var order = page.querySelector("[data-order]");
      if (page.dataset.loggedIn === "1") {
        order.textContent = "주문하기";
        order.href = page.dataset.checkoutUrl;
      } else {
        order.textContent = "로그인하고 주문하기";
        order.href = page.dataset.loginUrl;
      }
    }

    fetch(page.dataset.productsUrl, { headers: { Accept: "application/json" } })
      .then(function (res) {
        if (!res.ok) throw new Error("상품 정보를 받지 못했습니다");
        return res.json();
      })
      .then(function (data) {
        products = data;
        save(tidy(load()));
        render();
      })
      .catch(function () {
        page.querySelector("[data-cart-loading]").textContent =
          "상품 정보를 불러오지 못했습니다. 잠시 뒤 새로 고쳐 주세요.";
      });
  }

  // ---------- 시작 ----------

  // 주문서(checkout.js)가 같은 저장소와 금액 규칙을 쓰도록 내보낸다.
  window.SsaldamCart = {
    PACKS: PACKS,
    SHIPPING_FEE: SHIPPING_FEE,
    FREE_SHIPPING_FROM: FREE_SHIPPING_FROM,
    load: load,
    save: save,
    won: won,
  };

  showCount();
  window.addEventListener("storage", function (event) {
    if (event.key === KEY) showCount();
  });
  var box = document.querySelector("[data-buy]");
  if (box) setupBuyBox(box);
  var page = document.querySelector("[data-cart-page]");
  if (page) setupCartPage(page);
})();
