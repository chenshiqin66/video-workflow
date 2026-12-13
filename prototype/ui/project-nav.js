(function (root, factory) {
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  root.ProjectNav = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  var PROJECT_PAGE = /^(?:\.\/)?(?:project|research|script|work)\.html$/;

  function hrefWithProjectId(href, id) {
    if (!id || typeof href !== "string") return href;
    var hashAt = href.indexOf("#");
    var hash = hashAt >= 0 ? href.slice(hashAt) : "";
    var bare = hashAt >= 0 ? href.slice(0, hashAt) : href;
    var queryAt = bare.indexOf("?");
    var path = queryAt >= 0 ? bare.slice(0, queryAt) : bare;
    var query = queryAt >= 0 ? bare.slice(queryAt + 1) : "";
    if (!PROJECT_PAGE.test(path)) return href;
    var params = new URLSearchParams(query);
    params.set("id", id);
    return path + "?" + params.toString() + hash;
  }

  function stampProjectLinks(scope, id) {
    if (!scope || !id || typeof scope.querySelectorAll !== "function") return;
    var links = scope.querySelectorAll("a[href]");
    for (var i = 0; i < links.length; i++) {
      var href = links[i].getAttribute("href");
      var next = hrefWithProjectId(href, id);
      if (next !== href) links[i].setAttribute("href", next);
    }
  }

  // 从资料检索、口播稿、分镜设计点回「需求」时，地址经常不带 id。
  // 同一标签页里刚离开的那场对话可以接着开；从工作台进来则必须新开一场。
  function panelFromLocation(hash) {
    var name = String(hash || "").replace(/^#/, "");
    if (name === "research" || name === "script" || name === "work") return name;
    return "brief";
  }

  function resolveIntakeId(queryId, storedId, referrer) {
    if (queryId) return String(queryId);
    if (!storedId) return "";
    if (/\/(?:research|script|work)\.html(?:[?#]|$)/.test(String(referrer || ""))) {
      return String(storedId);
    }
    return "";
  }

  return {
    hrefWithProjectId: hrefWithProjectId,
    stampProjectLinks: stampProjectLinks,
    panelFromLocation: panelFromLocation,
    resolveIntakeId: resolveIntakeId,
  };
});
