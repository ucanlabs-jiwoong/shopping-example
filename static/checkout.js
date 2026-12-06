// 주문서와 결제 확인 화면. 장바구니 저장소는 cart.js(window.SsaldamCart)를 함께 쓴다.
(function () {
  "use strict";

  var Cart = window.SsaldamCart;

  function postJson(url, csrf, data) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify(data),
    }).then(function (res) {
      return res
        .json()
        .catch(function () {
          return { ok: false, message: "요청을 처리하지 못했습니다. 화면을 새로 고친 뒤 다시 시도해 주세요." };
        })
        .then(function (body) {
          body.httpStatus = res.status;
          return body;
        });
    });
  }

  // ---------- 주문서 ----------

  function setupCheckout(page) {
    var alertBox = page.querySelector("[data-checkout-alert]");
    var payMsg = page.querySelector("[data-pay-msg]");
    var payButton = page.querySelector("[data-pay]");
    var pendingNote = page.dataset.pendingNote;

    function stop(text, linkText, href) {
      page.querySelector("[data-checkout-loading]").hidden = true;
      alertBox.hidden = false;
      alertBox.textContent = text + " ";
      var a = document.createElement("a");
      a.href = href;
      a.textContent = linkText;
      alertBox.append(a);
    }

    function say(text) {
      payMsg.hidden = !text;
      payMsg.textContent = text || "";
    }

    function showFieldErrors(errors) {
      page.querySelectorAll("[data-err]").forEach(function (el) {
        var text = (errors || {})[el.dataset.err];
        el.hidden = !text;
        el.textContent = text || "";
        el.closest(".field").classList.toggle("has-error", !!text);
      });
    }

    fetch(page.dataset.productsUrl, { headers: { Accept: "application/json" } })
      .then(function (res) {
        if (!res.ok) throw new Error();
        return res.json();
      })
      .then(function (products) {
        var items = Cart.load();
        if (items.length === 0) {
          stop("장바구니에 담은 상품이 없습니다.", "상품 보러 가기", "/products");
          return;
        }
        var used = {};
        var changed = items.some(function (i) {
          var p = products[i.code];
          used[i.code] = (used[i.code] || 0) + i.qty;
          return !p || used[i.code] > p.limit;
        });
        if (changed) {
          stop("장바구니에 담은 상품의 판매 상태나 재고가 바뀌었습니다.", "장바구니에서 확인하기", "/cart");
          return;
        }

        var list = page.querySelector("[data-checkout-lines]");
        var subtotal = 0;
        items.forEach(function (i) {
          var p = products[i.code];
          subtotal += p.price * i.qty;
          var li = document.createElement("li");
          li.className = "receipt-line";
          var left = document.createElement("div");
          var name = document.createElement("p");
          name.className = "line-name";
          name.textContent = p.name;
          var meta = document.createElement("p");
          meta.className = "line-meta";
          meta.textContent = Cart.PACKS[i.pack] + " · " + Cart.won(p.price) + " × " + i.qty;
          left.append(name, meta);
          var total = document.createElement("p");
          total.className = "line-total";
          total.textContent = Cart.won(p.price * i.qty);
          li.append(left, total);
          list.append(li);
        });
        var shipping = subtotal >= Cart.FREE_SHIPPING_FROM ? 0 : Cart.SHIPPING_FEE;
        page.querySelector("[data-subtotal]").textContent = Cart.won(subtotal);
        page.querySelector("[data-shipping]").textContent = shipping === 0 ? "무료" : Cart.won(shipping);
        page.querySelector("[data-total]").textContent = Cart.won(subtotal + shipping);
        page.querySelector("[data-checkout-loading]").hidden = true;
        page.querySelector("[data-checkout-body]").hidden = false;
      })
      .catch(function () {
        page.querySelector("[data-checkout-loading]").textContent =
          "상품 정보를 불러오지 못했습니다. 잠시 뒤 새로 고쳐 주세요.";
      });

    if (!payButton) return; // 결제 키가 없으면 버튼이 없다.

    payButton.addEventListener("click", function () {
      if (typeof window.TossPayments !== "function") {
        say("결제창을 불러오지 못했습니다. 인터넷 연결을 확인하고 새로 고쳐 주세요.");
        return;
      }
      say("");
      showFieldErrors({});
      payButton.disabled = true;

      // 금액은 보내지 않는다. 서버가 상품표 가격으로 다시 계산해서 알려 준다.
      postJson(page.dataset.ordersUrl, page.dataset.csrf, {
        items: Cart.load(),
        recipient: page.querySelector("#f-recipient").value,
        phone: page.querySelector("#f-phone").value,
        address: page.querySelector("#f-address").value,
      })
        .then(function (order) {
          if (!order.ok) {
            showFieldErrors(order.errors);
            say(order.message || "주문을 저장하지 못했습니다.");
            payButton.disabled = false;
            return;
          }
          page.querySelector("[data-total]").textContent = Cart.won(order.amount);
          var payment = window.TossPayments(page.dataset.clientKey).payment({
            customerKey: window.TossPayments.ANONYMOUS,
          });
          return payment
            .requestPayment({
              method: "CARD",
              amount: { currency: "KRW", value: order.amount },
              orderId: order.orderId,
              orderName: order.orderName,
              successUrl: window.location.origin + page.dataset.successUrl,
              failUrl: window.location.origin + page.dataset.failUrl,
              customerName: order.customerName,
              customerEmail: order.customerEmail,
              card: { useEscrow: false, flowMode: "DEFAULT", useCardPoint: false, useAppCardOnly: false },
            })
            .catch(function (error) {
              // 결제창을 닫았거나 결제창에서 오류가 났다.
              var reason = error && error.message ? error.message + " " : "";
              say(reason + pendingNote + ". 다시 결제하려면 ‘테스트 결제하기’를 눌러 주세요.");
              payButton.disabled = false;
            });
        })
        .catch(function () {
          say("주문을 저장하지 못했습니다. 잠시 뒤 다시 시도해 주세요.");
          payButton.disabled = false;
        });
    });
  }

  // ---------- 결제 확인 ----------

  function setupConfirm(box) {
    var title = box.querySelector("[data-confirm-title]");
    var msg = box.querySelector("[data-confirm-msg]");

    function fail(text) {
      title.textContent = "결제를 끝내지 못했습니다";
      msg.textContent = text;
      box.querySelector("[data-confirm-links]").hidden = false;
    }

    postJson(box.dataset.confirmUrl, box.dataset.csrf, {
      paymentKey: box.dataset.paymentKey,
      orderId: box.dataset.orderId,
      amount: box.dataset.amount,
    })
      .then(function (result) {
        if (result.ok) {
          Cart.save([]); // 결제가 끝났으니 장바구니를 비운다.
          window.location.replace(result.receiptUrl);
        } else {
          fail(result.message || box.dataset.pendingNote + ".");
        }
      })
      .catch(function () {
        fail("결제 승인 응답을 받지 못했습니다. " + box.dataset.pendingNote + ". 이 화면을 새로 고치면 다시 확인합니다.");
      });
  }

  var checkout = document.querySelector("[data-checkout]");
  if (checkout) setupCheckout(checkout);
  var confirmBox = document.querySelector("[data-confirm]");
  if (confirmBox) setupConfirm(confirmBox);
})();
