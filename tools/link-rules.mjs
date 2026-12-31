/**
 * The two addresses check-external-links.mjs cannot judge by fetching them as they
 * are written. Separate from the script so both can be tested without a network.
 */

/**
 * Where to test an API base address.
 *
 * `https://coordination.libertynet.ai` is what a client is configured with. Nothing is
 * documented at its root, so a 404 there says nothing about whether it is right. What
 * the matrix does document is `GET /openapi.json`, so that is what must answer.
 *
 * Deliberately narrow. It applies only to the exact `base_url` of a group which
 * documents a contract as implemented and does not document `/`. A link a reader
 * clicks is still fetched as written: they would land on the 404.
 *
 * Returns the contract URL, or null when the address must be fetched as written.
 */
export function contractUrlFor(url, groups, { clickable = false } = {}) {
  if (clickable) return null;
  const base = url.replace(/\/$/, "");

  const documented = groups
    .filter((g) => g.base_url === base)
    .flatMap((g) => g.endpoints)
    .filter((e) => e.method === "GET" && e.status === "implemented")
    .map((e) => e.path);

  if (documented.includes("/") || !documented.includes("/openapi.json")) return null;
  return `${base}/openapi.json`;
}

/** Is the URL at this position something a reader clicks, rather than a value? */
export function isClickable(text, index) {
  return /(?:\]\(|href=\{?["'`]|<)$/.test(text.slice(Math.max(0, index - 8), index));
}

/** A 200 is not enough: an error page or a parked domain can answer 200 too. */
export function isOpenApi(body) {
  try {
    const doc = JSON.parse(body);
    return typeof doc.openapi === "string" && Object.keys(doc.paths ?? {}).length > 0;
  } catch {
    return false;
  }
}

/**
 * The docs site's own address, in the one file that declares it is not hosted.
 *
 * Only that file. The same address anywhere else is an ordinary link and fails like
 * one, so the declaration cannot be used to excuse a dead link on a page.
 */
export function isUnhostedDeclaration(url, files, hosting, declaredIn) {
  return (
    hosting.hosted === false &&
    url === hosting.url &&
    files.length === 1 &&
    files[0] === declaredIn
  );
}
