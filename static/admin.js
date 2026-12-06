// 삭제 버튼을 누르면 확인 창을 띄우고, 취소하면 요청을 보내지 않는다.
document.querySelectorAll("form[data-confirm]").forEach(function (form) {
  form.addEventListener("submit", function (event) {
    if (!window.confirm(form.dataset.confirm)) {
      event.preventDefault();
    }
  });
});
