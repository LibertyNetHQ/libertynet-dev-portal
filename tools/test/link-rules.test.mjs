import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { contractUrlFor, isClickable, isOpenApi, isUnhostedDeclaration } from "../link-rules.mjs";

const { groups } = JSON.parse(
  readFileSync(new URL("../../api-spec/status.json", import.meta.url), "utf8"),
);
const COORDINATION = "https://coordination.libertynet.ai";

test("the coordination base address is tested at its documented contract", () => {
  assert.equal(contractUrlFor(COORDINATION, groups), `${COORDINATION}/openapi.json`);
  assert.equal(contractUrlFor(`${COORDINATION}/`, groups), `${COORDINATION}/openapi.json`);
});

test("every other address is fetched as written", () => {
  for (const url of [
    "https://compute.libertynet.ai", // documents GET /
    "https://registry.libertynet.ai", // documents no contract
    `${COORDINATION}/nope`, // a path is not the base address
    "https://unknown.test",
  ]) {
    assert.equal(contractUrlFor(url, groups), null, url);
  }
});

test("a contract that is not implemented excuses nothing", () => {
  const base_url = "https://a.test";
  const planned = [{ base_url, endpoints: [{ method: "GET", path: "/openapi.json", status: "planned" }] }];
  assert.equal(contractUrlFor(base_url, planned), null);
});

test("a base address a reader can click is fetched as written", () => {
  assert.equal(contractUrlFor(COORDINATION, groups, { clickable: true }), null);

  const at = (text) => isClickable(text, text.indexOf("https://"));
  assert.equal(at(`see [the API](${COORDINATION})`), true);
  assert.equal(at(`<a href="${COORDINATION}">`), true);
  assert.equal(at(`<${COORDINATION}>`), true);
  assert.equal(at(`"base_url": "${COORDINATION}"`), false);
  assert.equal(at(`over \`${COORDINATION}\` and no private path`), false);
});

test("only a real OpenAPI document counts as an answer", () => {
  assert.equal(isOpenApi('{"openapi":"3.1.0","paths":{"/healthz":{}}}'), true);
  assert.equal(isOpenApi('{"openapi":"3.1.0","paths":{}}'), false);
  assert.equal(isOpenApi('{"error":"not found"}'), false);
  assert.equal(isOpenApi("<html>parked</html>"), false);
});

test("the unhosted address is accepted only where it is declared", () => {
  const url = "https://site.test";
  const file = "site/hosting.json";
  const off = { url, hosted: false };

  assert.equal(isUnhostedDeclaration(url, [file], off, file), true);
  assert.equal(isUnhostedDeclaration(url, [file, "README.md"], off, file), false);
  assert.equal(isUnhostedDeclaration(url, ["README.md"], off, file), false);
  assert.equal(isUnhostedDeclaration(`${url}/status`, [file], off, file), false);
  assert.equal(isUnhostedDeclaration(url, [file], { url, hosted: true }, file), false);
  assert.equal(isUnhostedDeclaration(url, [file], { url }, file), false);
});
