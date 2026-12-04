(function () {
  var slots = document.querySelectorAll("[data-arkaon-promo]");
  slots.forEach(function (slot) {
    var site = slot.getAttribute("data-site");
    fetch("/network/sites/" + encodeURIComponent(site) + "/feed")
      .then(function (response) { return response.json(); })
      .then(function (data) {
        slot.replaceChildren();
        if (!data.items || !data.items.length) {
          var empty = document.createElement("p");
          empty.textContent = "승인된 홍보물이 없습니다.";
          slot.appendChild(empty);
          return;
        }
        data.items.forEach(function (item) {
          var article = document.createElement("article");
          var image = document.createElement("img");
          image.alt = "";
          image.src = item.image_url;
          image.width = item.width_px;
          image.height = item.height_px;
          var title = document.createElement("h2");
          title.textContent = item.title;
          var text = document.createElement("p");
          text.textContent = item.text;
          var link = document.createElement("a");
          link.href = item.link_url;
          link.rel = "nofollow";
          link.textContent = "자세히 보기";
          article.append(image, title, text, link);
          slot.appendChild(article);
        });
      });
  });
})();
