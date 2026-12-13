const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const nav = require("./project-nav.js");

test("阶段链接带上原来的对话 id", () => {
  assert.equal(nav.hrefWithProjectId("project.html", "abc"), "project.html?id=abc");
  assert.equal(nav.hrefWithProjectId("research.html", "abc"), "research.html?id=abc");
  assert.equal(
    nav.hrefWithProjectId("research.html?project=p1", "abc"),
    "research.html?project=p1&id=abc"
  );
});

test("工作台和素材库链接不带对话 id", () => {
  assert.equal(nav.hrefWithProjectId("index.html", "abc"), "index.html");
  assert.equal(nav.hrefWithProjectId("library.html", "abc"), "library.html");
});

test("从别的阶段回到需求、地址上没有 id 时，仍打开同一场对话", () => {
  assert.equal(
    nav.resolveIntakeId("", "abc", "http://127.0.0.1:4174/research.html"),
    "abc"
  );
  assert.equal(
    nav.resolveIntakeId("", "abc", "http://127.0.0.1:4174/script.html?project=p"),
    "abc"
  );
  assert.equal(
    nav.resolveIntakeId("", "abc", "http://127.0.0.1:4174/work.html"),
    "abc"
  );
});

test("从工作台新建项目时，不沿用上一场对话", () => {
  assert.equal(
    nav.resolveIntakeId("", "abc", "http://127.0.0.1:4174/index.html"),
    ""
  );
  assert.equal(nav.resolveIntakeId("", "abc", ""), "");
});

test("地址栏里已有的 id 优先", () => {
  assert.equal(
    nav.resolveIntakeId("from-url", "stored", "http://127.0.0.1:4174/index.html"),
    "from-url"
  );
});

test("只给项目内链接盖上 id", () => {
  const links = [
    link("project.html"),
    link("index.html"),
    link("script.html"),
  ];
  nav.stampProjectLinks({ querySelectorAll: () => links }, "abc");
  assert.equal(links[0].href, "project.html?id=abc");
  assert.equal(links[1].href, "index.html");
  assert.equal(links[2].href, "script.html?id=abc");
});

test("四个阶段由地址哈希决定，未知哈希回到需求", () => {
  assert.equal(nav.panelFromLocation(""), "brief");
  assert.equal(nav.panelFromLocation("#brief"), "brief");
  assert.equal(nav.panelFromLocation("#research"), "research");
  assert.equal(nav.panelFromLocation("#script"), "script");
  assert.equal(nav.panelFromLocation("#work"), "work");
});

test("需求、检索、口播和分镜在同一张项目页里切换", () => {
  const page = fs.readFileSync(path.join(__dirname, "project.html"), "utf8");
  assert.match(page, /data-panel="research"/);
  assert.match(page, /id="panel-script"/);
  assert.match(page, /id="panel-work"/);
  assert.match(page, /class="research-layout"/);
  assert.match(page, /id="req-topic"/);
  assert.match(page, /原始需求/);
  assert.match(page, /提交资料，生成口播稿/);
  assert.match(page, /showPanel/);
  assert.match(page, /"hanyu"/);
  assert.match(page, /captureSurface/);
  assert.match(page, /韩愈/);
  assert.doesNotMatch(page, /href="research\.html"/);
  assert.doesNotMatch(page, /href="script\.html"/);
  assert.doesNotMatch(page, /href="work\.html"/);
  assert.doesNotMatch(page, /["']brief\.html/);
  assert.doesNotMatch(page, /["']research\.html/);
  assert.doesNotMatch(page, /["']script\.html/);
  assert.doesNotMatch(page, /["']work\.html/);
});

function link(href) {
  return {
    href,
    getAttribute() {
      return this.href;
    },
    setAttribute(_name, value) {
      this.href = value;
    },
  };
}
