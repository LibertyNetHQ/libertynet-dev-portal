/** Where the documentation is readable today: the page sources on GitHub. */
const DOCS = "https://github.com/LibertyNetHQ/libertynet-dev-portal/blob/main/docs-site";

/** Link to a documentation page by slug. The only place the dashboard names the base. */
export const docsUrl = (slug: string): string => `${DOCS}/${slug}.mdx`;
