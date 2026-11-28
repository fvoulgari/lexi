import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, expect, test } from "vitest";
import Library from "./Library.jsx";
import { copy } from "./copy.js";
import { collectionCopy } from "./collection-copy.js";

const owned = {
  id: "mine",
  name: "Mine",
  visibility: "private",
  can_edit: true,
  source_language: "el",
  target_language: "it",
};
const shared = {
  ...owned,
  id: "shared",
  name: "Shared",
  visibility: "published",
  can_edit: false,
  saved: true,
  owner_name: "Alba",
};
const published = {
  ...owned,
  id: "published",
  name: "Published",
  visibility: "published",
  can_import: true,
};
const existing = [owned, shared, published];
const sample = "italian,greek,word_type\nandare,πηγαίνω,verb";
const file = new File([sample], "cards.csv", { type: "text/csv" });
const simpleSample =
  "csv_format,base,learning,word_type,notes,tags\n" +
  "lexi-simple-v1,γεια,ciao,noun,,[]";
const simpleFile = new File([simpleSample], "simple.csv", { type: "text/csv" });
const result = {
  counts: { imported: 1, valid: 1, duplicate: 1, error: 1 },
  rows: [
    { row: 2, italian: "andare", greek: "πηγαίνω", status: "valid" },
    { row: 3, italian: "andare", greek: "πηγαίνω", status: "duplicate" },
    {
      row: 4,
      italian: "bad",
      greek: "",
      status: "error",
      errors: ["greek: required"],
    },
  ],
};
const server = setupServer(
  http.get("*/api/collections", () => HttpResponse.json(existing)),
  http.get("*/api/vocabulary", () =>
    HttpResponse.json({ items: [], total: 0 }),
  ),
  http.get("*/api/tags", () => HttpResponse.json([])),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterAll(() => server.close());
afterEach(() => server.resetHandlers());

function openLibrary(language = "en") {
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <MemoryRouter>
        <Library
          text={copy[language]}
          language={language}
          csrf="csrf"
          onLocked={() => {}}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

async function openImport(user, language = "en") {
  await user.click(
    screen.getByRole("button", { name: copy[language].toolsImport }),
  );
  return within(
    screen.getByRole("dialog", { name: copy[language].toolsImport }),
  );
}

async function chooseLanguage(user, scope, label, name) {
  const input = scope.getByRole("combobox", { name: label });
  await user.click(input);
  await user.clear(input);
  await user.type(input, name);
  await user.keyboard("{ArrowDown}{Enter}");
  expect(input).toHaveValue(name);
}

test("preselects an authorized destination and excludes collections without import access", async () => {
  const user = openLibrary();
  const scope = screen.getByRole("combobox", { name: "Collection" });
  await screen.findByRole("option", { name: "Mine" });
  await user.selectOptions(scope, "mine");
  const dialog = await openImport(user);
  expect(dialog.getByRole("combobox", { name: "Collection" })).toHaveValue(
    "mine",
  );
  expect(dialog.queryByRole("option", { name: "Shared" })).toBeNull();
  expect(dialog.getByRole("option", { name: "Published" })).toBeInTheDocument();
  await user.click(dialog.getAllByRole("button", { name: copy.en.cancel })[0]);
  await user.selectOptions(scope, "shared");
  expect(
    screen.getByRole("option", { name: "Shared · By Alba" }).selected,
  ).toBe(true);
  expect(screen.getByRole("button", { name: copy.en.addEntry })).toBeDisabled();
  const next = await openImport(user);
  expect(next.getByRole("combobox", { name: "Collection" })).toHaveValue("");
  expect(next.getByRole("button", { name: copy.en.csvPreview })).toBeDisabled();
  await user.click(next.getAllByRole("button", { name: copy.en.cancel })[0]);
  await user.selectOptions(scope, "");
  await user.click(screen.getByRole("button", { name: copy.en.addEntry }));
  const form = within(screen.getByRole("form", { name: copy.en.addEntry }));
  expect(form.queryByRole("option", { name: /Shared/ })).toBeNull();
});

test("keeps the file, refreshes the preview for each destination, and selects each new Collection", async () => {
  const created = [];
  const received = [];
  server.use(
    http.get("*/api/collections", () =>
      HttpResponse.json([...existing, ...created]),
    ),
    http.post("*/api/imports/preview", async ({ request }) => {
      const params = new URL(request.url).searchParams;
      expect(params.get("fixed_destination")).toBe("true");
      expect(await request.text()).toBe(sample);
      return HttpResponse.json(result);
    }),
    http.post("*/api/imports/confirm", async ({ request }) => {
      const params = new URL(request.url).searchParams;
      expect(request.headers.get("X-CSRF-Token")).toBe("csrf");
      expect(await request.text()).toBe(sample);
      const name = params.get("new_name");
      received.push(name);
      created.push({ ...owned, id: name, name, card_count: 1 });
      return HttpResponse.json({
        ...result,
        destination_collection: { id: name, name },
      });
    }),
  );
  const user = openLibrary();
  for (const name of ["Lezione 01", "Verbi"]) {
    const dialog = await openImport(user);
    await user.upload(dialog.getByLabelText("Choose CSV file"), file);
    await user.selectOptions(
      await dialog.findByRole("combobox", { name: "Collection" }),
      "mine",
    );
    await user.click(dialog.getByRole("button", { name: copy.en.csvPreview }));
    await dialog.findByRole("button", { name: "Import 1 card into Mine" });
    await user.click(dialog.getByRole("radio", { name: "New collection" }));
    expect(dialog.getByText("cards.csv")).toBeInTheDocument();
    expect(
      dialog.queryByRole("button", { name: "Duplicates (1)" }),
    ).not.toBeInTheDocument();
    await user.type(
      dialog.getByRole("textbox", { name: "Collection name" }),
      name,
    );
    if (dialog.getByRole("combobox", { name: "Base language" }).value !== "Greek")
      await chooseLanguage(user, dialog, "Base language", "Greek");
    if (dialog.getByRole("combobox", { name: "Learning language" }).value !== "Italian")
      await chooseLanguage(user, dialog, "Learning language", "Italian");
    // The preview is debounced and can be delayed while CI runs other tests.
    const confirm = await dialog.findByRole(
      "button",
      { name: `Import 1 card into ${name}` },
      { timeout: 3000 },
    );
    expect(dialog.getByRole("radio", { name: "Only you" })).toBeChecked();
    expect(
      dialog.getByRole("button", { name: `${copy.en.csvErrorRows} (1)` }),
    ).toBeInTheDocument();
    await user.dblClick(confirm);
    await screen.findByRole("heading", { name, exact: true });
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "Collection" })).toHaveValue(
        name,
      ),
    );
    expect(
      screen.getByText(`Imported into ${name} · 1 card`),
    ).toBeInTheDocument();
  }
  expect(received).toEqual(["Lezione 01", "Verbi"]);
});

test("lets the backend detect a simple template without rewriting it", async () => {
  let body = "";
  server.use(
    http.post("*/api/imports/preview", async ({ request }) => {
      body = await request.text();
      return HttpResponse.json(result);
    }),
  );
  const user = openLibrary();
  const dialog = await openImport(user);
  await user.click(dialog.getByRole("radio", { name: "New collection" }));
  await user.type(
    dialog.getByRole("textbox", { name: "Collection name" }),
    "Reversed simple",
  );
  await chooseLanguage(user, dialog, "Base language", "Greek");
  await chooseLanguage(user, dialog, "Learning language", "Italian");
  expect(dialog.getByRole("link", { name: copy.en.csvExample })).toHaveAttribute(
    "href",
    "/api/imports/example?format=template&source_language=el&target_language=it",
  );
  await user.upload(dialog.getByLabelText("Choose CSV file"), simpleFile);
  await user.click(dialog.getByRole("button", { name: copy.en.csvPreview }));
  await dialog.findByRole("button", {
    name: "Import 1 card into Reversed simple",
  });

  expect(body).toContain("csv_format,base,learning");
  expect(body).toContain("lexi-simple-v1,γεια,ciao");
  expect(body).toContain("γεια");
  expect(body).toContain("ciao");
  expect(body).not.toContain("text_el");
});

test("asks for explicit column mapping when headers are ambiguous", async () => {
  let previewUrl = "";
  server.use(
    http.post("*/api/imports/preview", ({ request }) => {
      previewUrl = request.url;
      return HttpResponse.json(result);
    }),
  );
  const ambiguous = new File(
    ["word,translation,part\nγεια,ciao,noun\n"],
    "ambiguous.csv",
    { type: "text/csv" },
  );
  const user = openLibrary();
  const dialog = await openImport(user);
  await user.selectOptions(
    dialog.getByRole("combobox", { name: "Collection" }),
    "mine",
  );
  await user.upload(dialog.getByLabelText("Choose CSV file"), ambiguous);
  await dialog.findByRole("combobox", { name: "Column mapping: word" });
  await user.selectOptions(
    dialog.getByRole("combobox", { name: "Column mapping: word" }),
    "text_el",
  );
  await user.selectOptions(
    dialog.getByRole("combobox", { name: "Column mapping: translation" }),
    "text_it",
  );
  await user.selectOptions(
    dialog.getByRole("combobox", { name: "Column mapping: part" }),
    "word_type",
  );
  await user.click(dialog.getByRole("button", { name: copy.en.csvPreview }));
  await dialog.findByRole("button", { name: /Import 1 card into Mine/ });
  const query = new URL(previewUrl).searchParams;
  expect(query.get("column_mapping")).toBe(
    JSON.stringify({
      word: "text_el",
      translation: "text_it",
      part: "word_type",
    }),
  );
});

test("creates an empty collection from the Vocabulary dialog without a CSV", async () => {
  const created = { ...owned, id: "created", name: "Standalone" };
  let body;
  server.use(
    http.get("*/api/collections", () =>
      HttpResponse.json([...existing, created]),
    ),
    http.post("*/api/collections", async ({ request }) => {
      expect(request.headers.get("X-CSRF-Token")).toBe("csrf");
      body = await request.json();
      return HttpResponse.json(created);
    }),
  );
  const user = openLibrary();
  await user.click(screen.getByRole("button", { name: "New collection" }));
  const dialog = await screen.findByRole("dialog", {
    name: copy.en.toolsImport,
  });
  expect(
    within(dialog).getByRole("radio", { name: "New collection" }),
  ).toBeChecked();
  expect(within(dialog).queryByRole("button", { name: copy.en.csvPreview })).toBeNull();
  expect(
    within(dialog).getByRole("button", { name: "Create collection" }),
  ).toBeDisabled();
  await user.type(
    within(dialog).getByRole("textbox", { name: "Collection name" }),
    "Standalone",
  );
  await chooseLanguage(user, within(dialog), "Base language", "Greek");
  await chooseLanguage(user, within(dialog), "Learning language", "Italian");
  await user.click(within(dialog).getByRole("radio", { name: "Public" }));
  await user.click(
    within(dialog).getByRole("button", { name: "Create collection" }),
  );
  await waitFor(() =>
    expect(body).toEqual({
      name: "Standalone",
      source_language: "el",
      target_language: "it",
      make_public: true,
    }),
  );
  await waitFor(() =>
    expect(
      screen.queryByRole("dialog", { name: copy.en.toolsImport }),
    ).toBeNull(),
  );
  await waitFor(() =>
    expect(screen.getByRole("combobox", { name: "Collection" })).toHaveValue(
      "created",
    ),
  );
});

test.each(["el", "it"])(
  "localizes the upload and destination controls in %s",
  async (language) => {
    const user = openLibrary(language);
    const dialog = await openImport(user, language);
    const text = collectionCopy[language];
    expect(dialog.getByLabelText(text.chooseCsv)).toHaveAttribute(
      "type",
      "file",
    );
    expect(
      dialog.getByRole("option", { name: text.chooseCollection }),
    ).toBeInTheDocument();
    await user.click(dialog.getByRole("radio", { name: text.newCollection }));
    expect(dialog.getByLabelText(text.name)).toBeInTheDocument();
    expect(dialog.getByText(text.choosePair)).toBeInTheDocument();
    const base = dialog.getByRole("combobox", { name: text.baseLanguage });
    const learning = dialog.getByRole("combobox", {
      name: text.learningLanguage,
    });
    expect(base).toHaveValue("");
    expect(learning).toHaveValue("");
    await user.click(base);
    await user.type(base, "日本語");
    expect(
      await screen.findByRole("option", { name: /^Japanese/ }),
    ).toBeInTheDocument();
    expect(
      dialog.getByRole("link", { name: copy[language].csvExample }),
    ).toHaveAttribute("href", "/api/imports/example?format=template");
    expect(dialog.getByText(copy[language].csvTemplateHelp)).toBeInTheDocument();
    expect(dialog.queryByRole("combobox", { name: /format/i })).toBeNull();
  },
);

test("distinguishes loading, unavailable collections, and a retryable error", async () => {
  let reply = "error";
  server.use(
    http.get("*/api/collections", async () => {
      const state = reply;
      await delay(80);
      return state === "error"
        ? HttpResponse.json(
            { error: { code: "request_failed" } },
            { status: 503 },
          )
        : HttpResponse.json([
            { ...published, can_import: false },
            shared,
            { ...owned, can_import: false },
          ]);
    }),
  );
  const user = openLibrary();
  const dialog = await openImport(user);
  expect(dialog.getByRole("status")).toHaveTextContent(
    collectionCopy.en.loading,
  );
  expect(dialog.getByRole("combobox", { name: "Collection" })).toBeDisabled();
  expect(await dialog.findByRole("alert")).toHaveTextContent(
    copy.en.errors.request_failed,
  );
  reply = "empty";
  await user.click(dialog.getByRole("button", { name: copy.en.retry }));
  expect(
    await dialog.findByText(collectionCopy.en.noImportCollections),
  ).toHaveAttribute("role", "status");
  expect(dialog.getByRole("combobox", { name: "Collection" })).toBeDisabled();
});

test("refreshes eligible destinations on open and uses the existing Collection ID alone", async () => {
  const recentlyCreated = {
    ...owned,
    id: "recent",
    name: "Recently created",
    source_language: "it",
    target_language: "el",
  };
  let listed = [owned, shared, published];
  server.use(
    http.get("*/api/collections", () => HttpResponse.json(listed)),
    http.post("*/api/imports/preview", ({ request }) => {
      expect(Object.fromEntries(new URL(request.url).searchParams)).toEqual({
        fixed_destination: "true",
        collection_id: "recent",
      });
      return HttpResponse.json(result);
    }),
  );
  const user = openLibrary();
  await screen.findByRole("option", { name: "Mine" });
  listed = [...listed, recentlyCreated];
  const dialog = await openImport(user);
  expect(
    await dialog.findByRole("option", { name: recentlyCreated.name }),
  ).toBeInTheDocument();
  expect(dialog.getByRole("option", { name: "Published" })).toBeInTheDocument();
  expect(dialog.queryByRole("option", { name: "Shared" })).toBeNull();
  expect(
    dialog.queryByRole("group", {
      name: collectionCopy.en.collectionLanguages,
    }),
  ).toBeNull();
  await user.selectOptions(
    dialog.getByRole("combobox", { name: "Collection" }),
    recentlyCreated.id,
  );
  await user.upload(dialog.getByLabelText("Choose CSV file"), file);
  await user.click(dialog.getByRole("button", { name: copy.en.csvPreview }));
  expect(
    await dialog.findByRole("button", {
      name: "Import 1 card into Recently created",
    }),
  ).toBeEnabled();
});

test("new Collection pair is required, maps to positional languages and invalidates the preview when changed", async () => {
  const requests = [];
  server.use(
    http.post("*/api/imports/preview", async ({ request }) => {
      const params = new URL(request.url).searchParams;
      const direction = [
        params.get("source_language"),
        params.get("target_language"),
      ];
      expect(await request.text()).toBe(sample);
      requests.push(direction);
      if (direction[0] === "en") await delay(100);
      return HttpResponse.json(result);
    }),
  );
  const user = openLibrary();
  const dialog = await openImport(user);
  await user.click(dialog.getByRole("radio", { name: "New collection" }));
  await user.type(
    dialog.getByRole("textbox", { name: "Collection name" }),
    "Lexi",
  );
  const base = dialog.getByRole("combobox", { name: "Base language" });
  const learning = dialog.getByRole("combobox", { name: "Learning language" });
  expect(base).toHaveValue("");
  expect(learning).toHaveValue("");
  await user.upload(dialog.getByLabelText("Choose CSV file"), file);
  expect(dialog.getByRole("button", { name: copy.en.csvPreview })).toBeDisabled();
  await chooseLanguage(user, dialog, "Base language", "Greek");
  await chooseLanguage(user, dialog, "Learning language", "Italian");
  await user.click(dialog.getByRole("button", { name: copy.en.csvPreview }));
  await dialog.findByRole("button", { name: "Import 1 card into Lexi" });
  await chooseLanguage(user, dialog, "Base language", "English");
  await chooseLanguage(user, dialog, "Learning language", "Danish");
  expect(
    dialog.queryByRole("button", { name: "Import 1 card into Lexi" }),
  ).toBeNull();
  expect(dialog.getByText(file.name)).toBeInTheDocument();
  expect(
    await dialog.findByRole("button", { name: "Import 1 card into Lexi" }),
  ).toBeEnabled();
  expect(requests).toEqual([
    ["el", "it"],
    ["en", "da"],
  ]);
});

test("requires visibility, consent, and a matching token for public imports", async () => {
  const requests = [];
  server.use(
    http.post("*/api/imports/preview", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(["preview", Object.fromEntries(params)]);
      return HttpResponse.json({ ...result, preview_token: "token" });
    }),
    http.post("*/api/imports/confirm", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(["confirm", Object.fromEntries(params)]);
      return HttpResponse.json({ ...result, destination_collection: published });
    }),
  );
  const user = openLibrary();
  await screen.findByRole("option", { name: "Mine" });
  let dialog = await openImport(user);
  await user.click(dialog.getByRole("radio", { name: "New collection" }));
  expect(dialog.getByRole("radio", { name: "Only you" })).toBeChecked();
  expect(dialog.getByText(collectionCopy.en.privateVisibilityHint)).toBeInTheDocument();
  await user.type(
    dialog.getByRole("textbox", { name: "Collection name" }),
    "Public import",
  );
  await chooseLanguage(user, dialog, "Base language", "Greek");
  await chooseLanguage(user, dialog, "Learning language", "Italian");
  await user.upload(dialog.getByLabelText("Choose CSV file"), file);
  await user.click(dialog.getByRole("button", { name: copy.en.csvPreview }));
  let confirm = await dialog.findByRole("button", {
    name: "Import 1 card into Public import",
  });
  expect(confirm).toBeEnabled();
  expect(dialog.queryByText(collectionCopy.en.publicationExplanation)).toBeNull();

  await user.click(
    dialog.getByRole("radio", { name: collectionCopy.en.published }),
  );
  expect(dialog.getByText(collectionCopy.en.publicVisibilityHint)).toBeInTheDocument();
  confirm = await dialog.findByRole("button", {
    name: collectionCopy.en.importAndPublish,
  });
  expect(dialog.getByText(collectionCopy.en.publicationExplanation)).toBeInTheDocument();
  expect(confirm).toBeDisabled();
  const consent = dialog.getByRole("checkbox", {
    name: collectionCopy.en.publicImportConsent,
  });
  expect(consent).not.toBeChecked();
  await user.click(consent);
  expect(confirm).toBeEnabled();
  await user.click(confirm);
  await waitFor(() =>
    expect(requests.some(([action]) => action === "confirm")).toBe(true),
  );
  const [, confirmParams] = requests.find(([action]) => action === "confirm");
  expect(confirmParams).toMatchObject({
    make_public: "true",
    confirm_public_exposure: "true",
    preview_token: "token",
    expected_valid: "1",
  });
  await waitFor(() =>
    expect(
      screen.queryByRole("dialog", { name: copy.en.toolsImport }),
    ).toBeNull(),
  );

  await user.selectOptions(
    screen.getByRole("combobox", { name: "Collection" }),
    "published",
  );
  dialog = await openImport(user);
  await user.upload(dialog.getByLabelText("Choose CSV file"), file);
  await user.click(dialog.getByRole("button", { name: copy.en.csvPreview }));
  confirm = await dialog.findByRole("button", {
    name: collectionCopy.en.importAndPublish,
  });
  expect(confirm).toBeDisabled();
  expect(
    dialog.getByText(collectionCopy.en.publicationExplanation),
  ).toBeInTheDocument();
  await user.click(
    dialog.getByRole("checkbox", { name: collectionCopy.en.publicImportConsent }),
  );
  expect(confirm).toBeEnabled();
  await user.click(confirm);
  await waitFor(() => expect(requests.filter(([a]) => a === "confirm")).toHaveLength(2));
  const [, existingParams] = requests.filter(([action]) => action === "confirm")[1];
  expect(existingParams).toMatchObject({
    collection_id: "published",
    confirm_public_exposure: "true",
    preview_token: "token",
  });
  expect(existingParams.make_public).toBeUndefined();
});

test.each(["el", "it"])(
  "uses the exact empty-state copy in %s",
  async (language) => {
    server.use(http.get("*/api/collections", () => HttpResponse.json([])));
    const user = openLibrary(language);
    const dialog = await openImport(user, language);
    expect(
      await dialog.findByText(collectionCopy[language].noImportCollections),
    ).toHaveAttribute("role", "status");
    expect(
      dialog.getByRole("combobox", { name: collectionCopy[language].collection }),
    ).toBeDisabled();
  },
);
