import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { MemoryRouter } from "react-router-dom";
import {
  beforeAll,
  afterAll,
  beforeEach,
  afterEach,
  test,
  expect,
} from "vitest";
import App from "./App.jsx";
import Practice from "./Practice.jsx";
import { copy } from "./copy.js";
let saves;
let fail;
const availablePairs = {
  pairs: [
    {
      key: "el-it",
      languages: ["el", "it"],
      directions: ["greek_to_italian", "italian_to_greek"],
      card_count: 1,
    },
    {
      key: "da-en",
      languages: ["da", "en"],
      directions: ["da_to_en", "en_to_da"],
      card_count: 2,
    },
  ],
};
const server = setupServer(
  http.get("*/api/collections", () => HttpResponse.json([])),
  http.get("*/api/practice/available-pairs", () =>
    HttpResponse.json(availablePairs),
  ),
  http.patch("*/api/account", async ({ request }) =>
    HttpResponse.json(await request.json()),
  ),
  http.get("*/api/units", () =>
    HttpResponse.json([
      { id: "u", code: "00", title: "Benvenuti", card_count: 10 },
    ]),
  ),
  http.get("*/api/auth/session", () =>
    HttpResponse.json({ authenticated: true, csrf_token: "csrf" }),
  ),
  http.get("*/api/profiles", () =>
    HttpResponse.json([
      {
        id: "f",
        display_name: "Foteini",

        preferred_direction: "greek_to_italian",
        default_session_size: 25,
      },
    ]),
  ),
  http.get("*/api/profiles/f/progress", () =>
    HttpResponse.json({
      vocabulary_count: 1,
      total_reviews: 0,
      entries_practised: 0,
      difficult_entries: 0,
      counts: { again: 0, hard: 0, easy: 0 },
      directions: [],
      units: [],
      recent_session: null,
    }),
  ),
  http.post("*/api/sessions", () =>
    HttpResponse.json({
      id: "s",
      available: 1,
      requested_size: 25,
      cards: [
        {
          position: 0,
          entry_id: "e",
          snapshot: {
            italian: "la casa",
            word_type: "noun",
            unit: { code: "00", title: "Benvenuti" },
            greek: "το σπίτι",
            italian_gender: "feminine",
            italian_plural: "le case",
            pronunciation: "KA-za",
            notes: "welcome",
          },
        },
      ],
    }),
  ),
  http.post("*/api/sessions/s/cards/0/reveal", () =>
    HttpResponse.json({ revealed: true }),
  ),
  http.post("*/api/sessions/s/cards/0/reviews", async ({ request }) => {
    expect(request.headers.get("X-CSRF-Token")).toBe("csrf");
    saves.push(await request.json());
    if (fail)
      return HttpResponse.json(
        { error: { code: "service_unavailable" } },
        { status: 503 },
      );
    return HttpResponse.json({ id: "r" });
  }),
  http.get("*/api/sessions/s/summary", () =>
    HttpResponse.json({
      total: 1,
      counts: { again: 0, hard: 1, easy: 0 },
      remembered: 100,
      needs_practice: [],
    }),
  ),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterAll(() => server.close());
afterEach(() => server.resetHandlers());
beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  localStorage.setItem("notebook-language", "en");
  saves = [];
  fail = false;
});
function openPractice(
  path = "/practice",
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
) {
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
test("keyboard reveal conceals hints and a failed save retries before advancing to summary", async () => {
  openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  expect(await screen.findByText(/Only 1 cards/)).toBeInTheDocument();
  expect(screen.getByText("Greek → Italian")).toBeInTheDocument();
  expect(screen.queryByText("00 · Benvenuti")).not.toBeInTheDocument();
  expect(screen.getByText("Noun")).toBeInTheDocument();
  expect(screen.queryByText("la casa")).not.toBeInTheDocument();
  expect(screen.queryByText("welcome")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Hard" })).toBeDisabled();
  const reveal = screen.getByRole("button", { name: /Tap to reveal answer/ });
  reveal.focus();
  await user.keyboard("{Enter}");
  expect(await screen.findByText("la casa")).toBeInTheDocument();
  expect(screen.getByText("KA-za")).toBeInTheDocument();
  expect(screen.queryByText("welcome")).not.toBeInTheDocument();
  fail = true;
  await user.click(screen.getByRole("button", { name: "Hard" }));
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(screen.getByText("la casa")).toBeInTheDocument();
  expect(screen.getByText("Selected rating: Hard")).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Reverse this card" }),
  ).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "Finish and see summary" }),
  ).toBeDisabled();
  fail = false;
  await user.click(screen.getByRole("button", { name: "Retry" }));
  expect(
    await screen.findByRole("heading", { name: "Session summary" }),
  ).toBeInTheDocument();
  expect(await screen.findByText("You recalled 100%")).toBeInTheDocument();
  expect(saves).toEqual([
    { direction: "greek_to_italian", rating: "hard" },
    { direction: "greek_to_italian", rating: "hard" },
  ]);
  await user.click(screen.getByRole("button", { name: "Practice Again" }));
  expect(
    await screen.findByRole("button", { name: "Start practice" }),
  ).toBeInTheDocument();
});

test("switching direction retains the queue and requires a fresh reveal", async () => {
  openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  await user.click(
    await screen.findByRole("button", { name: "Tap to reveal answer" }),
  );
  expect(await screen.findByText("la casa")).toBeInTheDocument();
  await chooseDirection(user, "italian_to_greek");
  expect(screen.getByRole("button", { name: "Hard" })).toBeDisabled();
  expect(screen.queryByText("το σπίτι")).not.toBeInTheDocument();
  expect(screen.queryByText("KA-za")).not.toBeInTheDocument();
  await user.click(
    screen.getByRole("button", { name: "Tap to reveal answer" }),
  );
  await user.click(await screen.findByRole("button", { name: "Easy" }));
  expect(
    await screen.findByRole("heading", { name: "Session summary" }),
  ).toBeInTheDocument();
  expect(saves).toEqual([{ direction: "italian_to_greek", rating: "easy" }]);
});

test("zero matches remain in setup with an explanation", async () => {
  server.use(
    http.post("*/api/sessions", () =>
      HttpResponse.json({ error: { code: "no_matches" } }, { status: 409 }),
    ),
  );
  openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(screen.getByRole("radio", { name: "All", exact: true }));
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "No cards match your selection.",
  );
  expect(screen.getByRole("button", { name: "Start practice" })).toBeEnabled();
});

test("finishing without a review is defined and reloading starts fresh setup", async () => {
  server.use(
    http.get("*/api/sessions/s/summary", () =>
      HttpResponse.json({
        total: 0,
        counts: { again: 0, hard: 0, easy: 0 },
        remembered: 0,
        needs_practice: [],
      }),
    ),
  );
  const view = openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  await user.click(
    await screen.findByRole("button", { name: "Finish and see summary" }),
  );
  await screen.findByText(copy.en.noReviews);
  expect(screen.queryByText(/%/)).not.toBeInTheDocument();
  expect(screen.getByText(/No reviews yet/)).toBeInTheDocument();
  await user.click(screen.getByRole("link", { name: "Return Home" }));
  expect(
    await screen.findByRole("heading", { name: "Welcome, Foteini" }),
  ).toBeInTheDocument();
  view.unmount();
  openPractice();
  expect(
    await screen.findByRole("button", { name: "Start practice" }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Tap to reveal answer" }),
  ).not.toBeInTheDocument();
});

test("Memory blank becomes available after revealing the answer", async () => {
  openPractice();
  const user = userEvent.setup();
  await user.click(
    await screen.findByRole("button", { name: "Start practice" }),
  );
  expect(screen.queryByText("la casa")).not.toBeInTheDocument();
  const memoryBlank = screen.getByRole("button", { name: "Memory blank" });
  expect(memoryBlank).toBeDisabled();

  await user.click(
    screen.getByRole("button", { name: "Tap to reveal answer" }),
  );
  expect(await screen.findByText("la casa")).toBeVisible();
  expect(saves).toEqual([]);
  expect(memoryBlank).toBeEnabled();
  await user.click(memoryBlank);
  await screen.findByRole("heading", { name: "Session summary" });
  expect(saves).toEqual([{ direction: "greek_to_italian", rating: "again" }]);
});

test("a lost reveal can be retried before saving Memory blank and retrying a lost review", async () => {
  let revealAttempts = 0;
  server.use(
    http.post("*/api/sessions/s/cards/0/reveal", () => {
      revealAttempts += 1;
      return revealAttempts === 1
        ? HttpResponse.error()
        : HttpResponse.json({ revealed: true });
    }),
    http.post("*/api/sessions/s/cards/0/reviews", async ({ request }) => {
      saves.push(await request.json());
      return saves.length === 1
        ? HttpResponse.error()
        : HttpResponse.json({ id: "r" });
    }),
  );
  openPractice();
  const user = userEvent.setup();
  await user.click(
    await screen.findByRole("button", { name: "Start practice" }),
  );
  await user.click(
    screen.getByRole("button", { name: "Tap to reveal answer" }),
  );
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(screen.queryByText("la casa")).not.toBeInTheDocument();
  expect(saves).toEqual([]);

  await user.click(
    screen.getByRole("button", { name: "Tap to reveal answer" }),
  );
  expect(await screen.findByText("la casa")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Memory blank" }));
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Finish and see summary" }),
  ).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Retry" }));
  await screen.findByRole("heading", { name: "Session summary" });
  expect(revealAttempts).toBe(2);
  expect(saves).toEqual([
    { direction: "greek_to_italian", rating: "again" },
    { direction: "greek_to_italian", rating: "again" },
  ]);
});

test("ratings stay disabled while reveal or review is saving", async () => {
  let accept;
  server.use(
    http.post(
      "*/api/sessions/s/cards/0/reviews",
      () =>
        new Promise((resolve) => {
          accept = () => resolve(HttpResponse.json({ id: "r" }));
        }),
    ),
  );
  openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  await user.click(
    await screen.findByRole("button", { name: "Tap to reveal answer" }),
  );
  await user.click(await screen.findByRole("button", { name: "Hard" }));
  expect(await screen.findByText(copy.en.savingAnswer)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Hard" })).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "Reverse this card" }),
  ).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "Finish and see summary" }),
  ).toBeDisabled();
  expect(
    screen.queryByRole("heading", { name: "Session summary" }),
  ).not.toBeInTheDocument();
  accept();
  expect(
    await screen.findByRole("heading", { name: "Session summary" }),
  ).toBeInTheDocument();
});

test("a lost response retries the selected review before switching the remaining queue", async () => {
  let sessions = 0;
  const accepted = new Map();
  server.use(
    http.post("*/api/sessions", () => {
      sessions += 1;
      return HttpResponse.json({
        id: "s",
        requested_size: 10,
        available: 2,
        cards: [
          { position: 0, snapshot: { italian: "la casa", greek: "το σπίτι" } },
          {
            position: 1,
            snapshot: { italian: "il libro", greek: "το βιβλίο" },
          },
        ],
      });
    }),
    http.post("*/api/sessions/s/cards/:position/reveal", () =>
      HttpResponse.json({ revealed: true }),
    ),
    http.post(
      "*/api/sessions/s/cards/:position/reviews",
      async ({ request, params }) => {
        const body = await request.json();
        saves.push(body);
        const previous = accepted.get(params.position);
        if (previous) {
          expect(body).toEqual(previous);
          return HttpResponse.json({ id: "r0" });
        }
        accepted.set(params.position, body);
        if (params.position === "0") return HttpResponse.error();
        return HttpResponse.json({ id: "r1" });
      },
    ),
  );
  openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  await user.click(
    await screen.findByRole("button", { name: "Tap to reveal answer" }),
  );
  await user.dblClick(await screen.findByRole("button", { name: "Hard" }));
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(saves).toHaveLength(1);
  expect(screen.getByText("Selected rating: Hard")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "la casa" })).toBeInTheDocument();
  await user.dblClick(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("το βιβλίο")).toBeInTheDocument();
  expect(saves).toHaveLength(2);
  expect(
    screen.getByRole("button", { name: "Finish and see summary" }),
  ).toBeEnabled();
  await chooseDirection(user, "italian_to_greek");
  expect(screen.queryByText("το βιβλίο")).not.toBeInTheDocument();
  expect(screen.getByText("il libro")).toBeInTheDocument();
  await user.click(
    screen.getByRole("button", { name: "Tap to reveal answer" }),
  );
  await user.click(await screen.findByRole("button", { name: "Easy" }));
  expect(
    await screen.findByRole("heading", { name: "Session summary" }),
  ).toBeInTheDocument();
  expect(sessions).toBe(1);
  expect([...accepted.values()]).toEqual([
    { direction: "greek_to_italian", rating: "hard" },
    { direction: "italian_to_greek", rating: "easy" },
  ]);
});

test("category practice combines selections, explains shortages and reaches summary", async () => {
  server.use(
    http.get("*/api/collections", () =>
      HttpResponse.json([{ id: "u", name: "00 — Benvenuti" }]),
    ),
    http.get("*/api/tags", () =>
      HttpResponse.json([{ id: "t", name: "Home" }]),
    ),
    http.post("*/api/sessions", async ({ request }) => {
      expect(await request.json()).toEqual({
        profile_id: "f",
        direction: "italian_to_greek",
        size: 10,
        collection_ids: ["u"],
        word_types: ["noun", "verb"],
      });
      return HttpResponse.json({
        id: "s",
        requested_size: 10,
        available: 1,
        cards: [
          { position: 0, snapshot: { italian: "la casa", greek: "το σπίτι" } },
        ],
      });
    }),
  );
  openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(
    screen.getByRole("radio", { name: "Selected collections", exact: true }),
  );
  await user.click(await screen.findByLabelText("00 — Benvenuti"));
  await user.click(screen.getByText("Card type", { selector: "summary" }));
  await user.click(screen.getByLabelText("Noun"));
  await user.click(screen.getByLabelText("Verb"));
  expect(screen.queryByRole("group", { name: "Tags" })).not.toBeInTheDocument();
  await chooseDirection(user, "italian_to_greek");
  await user.click(screen.getByRole("radio", { name: "10", exact: true }));
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  expect(
    await screen.findByRole("heading", { name: "Random practice" }),
  ).toBeInTheDocument();
  expect(screen.getByText(/Only 1 cards/)).toBeInTheDocument();
  expect(screen.getByText("la casa")).toBeInTheDocument();
  await user.click(
    screen.getByRole("button", { name: "Tap to reveal answer" }),
  );
  await user.click(await screen.findByRole("button", { name: "Hard" }));
  expect(
    await screen.findByRole("heading", { name: "Session summary" }),
  ).toBeInTheDocument();
  expect(saves).toEqual([{ direction: "italian_to_greek", rating: "hard" }]);
  await user.click(screen.getByRole("button", { name: "Practice Again" }));
  expect(
    screen.getByRole("radio", { name: "Random cards", exact: true }),
  ).toBeChecked();
});

test("empty category selections offer clear filters and library actions", async () => {
  server.use(
    http.get("*/api/units", () => HttpResponse.json([])),
    http.get("*/api/tags", () => HttpResponse.json([])),
    http.post("*/api/sessions", () =>
      HttpResponse.json({ error: { code: "no_matches" } }, { status: 409 }),
    ),
  );
  openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(screen.getByText("Card type", { selector: "summary" }));
  await user.click(screen.getByLabelText("Noun"));
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Clear filters");
  expect(screen.getByRole("link", { name: "Vocabulary" })).toHaveAttribute(
    "href",
    "/vocabulary",
  );
  await user.click(screen.getByRole("button", { name: "Clear selections" }));
  expect(screen.queryByLabelText("No unit")).not.toBeInTheDocument();
});

test("difficult selection follows direction and uses the review flow", async () => {
  let selection;
  server.use(
    http.get("*/api/profiles/f/difficult-entries", ({ request }) =>
      HttpResponse.json(
        new URL(request.url).searchParams.get("direction") ===
          "greek_to_italian"
          ? [
              {
                entry: { id: "e", italian: "la casa", greek: "το σπίτι" },
                difficulty: 0.5,
                reviews: 1,
              },
            ]
          : [],
      ),
    ),
    http.post("*/api/sessions", async ({ request }) => {
      selection = await request.json();
      return HttpResponse.json({
        id: "s",
        available: 1,
        requested_size: 25,
        cards: [
          {
            position: 0,
            entry_id: "e",
            snapshot: { italian: "la casa", greek: "το σπίτι" },
          },
        ],
      });
    }),
  );
  openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(
    screen.getByRole("radio", { name: "Difficult cards", exact: true }),
  );
  expect(await screen.findByText("1 available card")).toBeInTheDocument();
  expect(screen.queryByRole("listitem")).not.toBeInTheDocument();
  expect(screen.queryByText("View cards")).not.toBeInTheDocument();
  expect(screen.getByText("1 available card").tagName).toBe("SPAN");
  await chooseDirection(user, "italian_to_greek");
  expect(await screen.findByText(/No difficult cards/)).toBeInTheDocument();
  expect(screen.queryByRole("listitem")).not.toBeInTheDocument();
  await chooseDirection(user, "greek_to_italian");
  await screen.findByText("1 available card");
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  await user.click(
    await screen.findByRole("button", { name: "Tap to reveal answer" }),
  );
  await user.click(await screen.findByRole("button", { name: "Hard" }));
  expect(
    await screen.findByRole("heading", { name: "Session summary" }),
  ).toBeInTheDocument();
  expect(selection).toEqual({
    profile_id: "f",
    direction: "greek_to_italian",
    size: 25,
    mode: "difficult",
  });
});

test.each(["reveal", "reviews"])(
  "a deleted card at %s is skipped with an adjusted count and the remaining queue preserved",
  async (stage) => {
    server.use(
      http.post("*/api/sessions", () =>
        HttpResponse.json({
          id: "s",
          requested_size: 10,
          available: 2,
          cards: [
            {
              position: 0,
              entry_id: "e",
              snapshot: { italian: "la casa", greek: "το σπίτι" },
            },
            {
              position: 1,
              entry_id: "b",
              snapshot: { italian: "il libro", greek: "το βιβλίο" },
            },
          ],
        }),
      ),
      http.post(`*/api/sessions/s/cards/0/${stage}`, () =>
        HttpResponse.json(
          { error: { code: "entry_deleted" } },
          { status: 409 },
        ),
      ),
      http.post("*/api/sessions/s/cards/1/reveal", () =>
        HttpResponse.json({ revealed: true }),
      ),
      http.post("*/api/sessions/s/cards/1/reviews", () =>
        HttpResponse.json({ id: "r1" }),
      ),
    );
    openPractice();
    const user = userEvent.setup();
    await screen.findByText("Foteini");
    await user.click(screen.getByRole("button", { name: "Start practice" }));
    await user.click(
      await screen.findByRole("button", { name: "Tap to reveal answer" }),
    );
    if (stage === "reviews")
      await user.click(await screen.findByRole("button", { name: "Hard" }));
    expect(
      await screen.findByText(
        /It was skipped and the session count was adjusted/,
      ),
    ).toBeInTheDocument();
    expect(await screen.findByText("το βιβλίο")).toBeInTheDocument();
    expect(screen.getByText("Foteini · 1 / 1")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Finish and see summary" }),
    ).toBeEnabled();
    await user.click(
      screen.getByRole("button", { name: "Tap to reveal answer" }),
    );
    await user.click(await screen.findByRole("button", { name: "Easy" }));
    expect(
      await screen.findByRole("heading", { name: "Session summary" }),
    ).toBeInTheDocument();
  },
);

test("deleting the final unreviewed card reaches a zero-review summary with an explanation", async () => {
  server.use(
    http.post("*/api/sessions/s/cards/0/reveal", () =>
      HttpResponse.json({ error: { code: "entry_deleted" } }, { status: 409 }),
    ),
    http.get("*/api/sessions/s/summary", async () => {
      // Exercise a response that arrives after the summary screen opens.
      await delay(100);
      return HttpResponse.json({
        total: 0,
        counts: { again: 0, hard: 0, easy: 0 },
        remembered: 0,
        needs_practice: [],
      });
    }),
  );
  openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  await user.click(
    await screen.findByRole("button", { name: "Tap to reveal answer" }),
  );
  expect(
    await screen.findByRole("heading", { name: "Session summary" }),
  ).toBeInTheDocument();
  expect(screen.getByText(/It was skipped/)).toBeInTheDocument();
  expect(await screen.findByText(copy.en.noReviews)).toBeInTheDocument();
  expect(screen.queryByText(/%/)).not.toBeInTheDocument();
});

test("mixed setup follows the reveal, review and summary journey", async () => {
  let body;
  server.use(
    http.post("*/api/sessions", async ({ request }) => {
      body = await request.json();
      return HttpResponse.json({
        id: "s",
        available: 1,
        requested_size: null,
        cards: [
          {
            position: 0,
            entry_id: "e",
            snapshot: { italian: "casa", greek: "σπίτι" },
          },
        ],
      });
    }),
  );
  openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(
    screen.getByRole("radio", { name: "Mixed practice", exact: true }),
  );
  await user.click(screen.getByRole("radio", { name: "All", exact: true }));
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  expect(
    await screen.findByRole("heading", { name: "Mixed practice" }),
  ).toBeInTheDocument();
  expect(body).toEqual({
    profile_id: "f",
    direction: "greek_to_italian",
    size: null,
    mode: "mixed",
  });
  await user.click(
    screen.getByRole("button", { name: "Tap to reveal answer" }),
  );
  await user.click(screen.getByRole("button", { name: "Easy" }));
  expect(
    await screen.findByRole("heading", { name: "Session summary" }),
  ).toBeInTheDocument();
});

async function chooseDirection(user, value) {
  const group = screen.queryByRole("group", { name: "Practice direction" });
  if (group) {
    await user.click(
      screen.getByRole("radio", {
        name:
          value === "greek_to_italian" ? "Greek → Italian" : "Italian → Greek",
        exact: true,
      }),
    );
  } else {
    await user.click(screen.getByRole("button", { name: "Reverse this card" }));
  }
}

test("setup uses owned profile defaults and never submits hidden tags", async () => {
  let tagRequests = 0;
  let submissions = 0;
  let payload;
  server.use(
    http.get("*/api/profiles", () =>
      HttpResponse.json([
        {
          id: "f",
          display_name: "Foteini",

          preferred_direction: "greek_to_italian",
          default_session_size: 50,
        },
        {
          id: "s",
          display_name: "Spyros",

          preferred_direction: "greek_to_italian",
          default_session_size: 10,
        },
      ]),
    ),
    http.get("*/api/collections", () =>
      HttpResponse.json([{ id: "u", name: "00 — Benvenuti" }]),
    ),
    http.get("*/api/tags", () => {
      tagRequests++;
      return HttpResponse.json([]);
    }),
    http.post("*/api/sessions", async ({ request }) => {
      submissions++;
      payload = await request.json();
      return HttpResponse.json(
        { error: { code: "no_matches" } },
        { status: 409 },
      );
    }),
  );
  openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  expect(screen.getByRole("radio", { name: "50", exact: true })).toBeChecked();
  expect(
    screen.getByRole("radio", { name: "Greek → Italian", exact: true }),
  ).toBeChecked();
  await user.click(
    screen.getByRole("radio", { name: "Selected collections", exact: true }),
  );
  await user.click(await screen.findByLabelText("00 — Benvenuti"));
  await user.click(screen.getByRole("radio", { name: "10", exact: true }));
  expect(screen.queryByLabelText("Learner profile")).not.toBeInTheDocument();
  expect(submissions).toBe(0);
  await user.click(
    screen.getByRole("button", { name: "Start practice", exact: true }),
  );
  await screen.findByRole("alert");
  expect(payload).toEqual({
    profile_id: "f",
    direction: "greek_to_italian",
    size: 10,
    collection_ids: ["u"],
  });
  expect(submissions).toBe(1);
  expect(tagRequests).toBe(0);
});

test.each([
  ["el", 1, "1 διαθέσιμη κάρτα"],
  ["el", 4, "4 διαθέσιμες κάρτες"],
  ["en", 1, "1 available card"],
  ["en", 4, "4 available cards"],
  ["it", 1, "1 scheda disponibile"],
  ["it", 4, "4 schede disponibili"],
])(
  "available-card badge uses the query count in %s (%s)",
  async (language, count, expected) => {
    server.use(
      http.get("*/api/profiles/f/difficult-entries", () =>
        HttpResponse.json(
          Array.from({ length: count }, (_, i) => ({
            entry: { id: String(i), italian: "casa", greek: "σπίτι" },
          })),
        ),
      ),
    );
    localStorage.setItem("notebook-language", language);
    openPractice();
    const user = userEvent.setup();
    await screen.findByText("Foteini");
    await user.click(
      screen.getByRole("radio", {
        name: copy[language].setupDifficultPractice,
        exact: true,
      }),
    );
    expect(await screen.findByText(expected)).toBeVisible();
  },
);

test("direction loading, failure and retry never retain another direction count", async () => {
  let finish;
  const pending = new Promise((resolve) => {
    finish = resolve;
  });
  let fail = true;
  server.use(
    http.get("*/api/profiles", () =>
      HttpResponse.json([
        {
          id: "f",
          display_name: "Foteini",
          practice_unit_ids: ["u"],
          preferred_direction: "greek_to_italian",
          default_session_size: 25,
        },
        {
          id: "s",
          display_name: "Spyros",
          practice_unit_ids: ["u"],
          preferred_direction: "greek_to_italian",
          default_session_size: 25,
        },
      ]),
    ),
    http.get(
      "*/api/profiles/:id/difficult-entries",
      async ({ request, params }) => {
        if (params.id === "s") return HttpResponse.json([]);
        if (
          new URL(request.url).searchParams.get("direction") ===
          "greek_to_italian"
        ) {
          return HttpResponse.json([
            { entry: { id: "e", italian: "casa", greek: "σπίτι" } },
          ]);
        }
        await pending;
        return fail
          ? HttpResponse.json(
              { error: { code: "service_unavailable" } },
              { status: 503 },
            )
          : HttpResponse.json([]);
      },
    ),
  );
  openPractice();
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(
    screen.getByRole("radio", { name: "Difficult cards", exact: true }),
  );
  await screen.findByText("1 available card");
  await chooseDirection(user, "italian_to_greek");
  expect(screen.queryByText("1 available card")).not.toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent(copy.en.loadingCards);
  finish();
  expect(await screen.findByRole("alert")).toHaveTextContent(
    copy.en.errors.service_unavailable,
  );
  expect(screen.queryByText("1 available card")).not.toBeInTheDocument();
  fail = false;
  await user.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByText(copy.en.noDifficultEntries);
  expect(screen.queryByText(/available card/)).not.toBeInTheDocument();
  await chooseDirection(user, "greek_to_italian");
  await screen.findByText("1 available card");
  expect(screen.queryByLabelText("Learner profile")).not.toBeInTheDocument();
});

test("visible collections can be selected directly without profile assignment", async () => {
  server.use(
    http.get("*/api/profiles", () =>
      HttpResponse.json([
        {
          id: "f",
          display_name: "Foteini",
          preferred_direction: "greek_to_italian",
          default_session_size: 25,
        },
      ]),
    ),
    http.get("*/api/collections", () =>
      HttpResponse.json([
        { id: "u", name: "00 — Benvenuti" },
        { id: "v", name: "01 — Un nuovo inizio" },
      ]),
    ),
    http.post("*/api/sessions", async ({ request }) => {
      const body = await request.json();
      expect(body.collection_ids).toEqual(["v"]);
      expect(body.word_types).toEqual(["noun"]);
      return HttpResponse.json({
        id: "s",
        requested_size: 25,
        available: 1,
        cards: [{ position: 0, snapshot: { italian: "casa", greek: "σπίτι" } }],
      });
    }),
  );
  localStorage.setItem("notebook-profile", "f");
  openPractice();
  const user = userEvent.setup();
  await user.click(
    await screen.findByRole("radio", {
      name: "Selected collections",
      exact: true,
    }),
  );
  expect(await screen.findByLabelText("00 — Benvenuti")).toBeInTheDocument();
  await user.click(screen.getByLabelText("01 — Un nuovo inizio"));
  await user.click(screen.getByText("Card type", { selector: "summary" }));
  await user.click(screen.getByLabelText("Noun"));
  expect(
    screen.queryByRole("link", { name: "Practice units" }),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  expect(
    await screen.findByRole("button", { name: "Tap to reveal answer" }),
  ).toBeInTheDocument();
});

const practiceSummaryCards = [
  {
    id: "review-a",
    snapshot: { italian: "la casa", greek: "το σπίτι" },
    rating: "again",
  },
  {
    id: "review-b",
    snapshot: { italian: "il libro", greek: "το βιβλίο" },
    rating: "hard",
  },
  {
    id: "review-c",
    snapshot: { italian: "la chiave", greek: "το κλειδί" },
    rating: "again",
  },
];
async function completeWithSummary(data, language = "el") {
  server.use(
    http.get("*/api/sessions/s/summary", () => HttpResponse.json(data)),
  );
  localStorage.setItem("notebook-language", language);
  openPractice();
  const text = copy[language];
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(screen.getByRole("button", { name: text.startPractice }));
  await user.click(
    await screen.findByRole("button", { name: text.finishPractice }),
  );
  const heading = await screen.findByRole("heading", {
    name: text.sessionSummary,
  });
  await screen.findByText(
    (data.total === 1 ? text.summaryReviewOne : text.summaryReviews).replace(
      "{count}",
      data.total,
    ),
  );
  return { user, panel: heading.closest(".session-summary"), text };
}

test("completed summary shows review counts, combined recall and a closed disclosure counted from the actual list", async () => {
  const { user, panel } = await completeWithSummary({
    total: 5,
    counts: { again: 2, hard: 1, easy: 2 },
    remembered: 60,
    needs_practice: practiceSummaryCards,
  });
  expect(
    within(panel.querySelector("header")).getByText("5 αξιολογήσεις"),
  ).toBeInTheDocument();
  expect(within(panel).getByText("Θυμήθηκες το 60%")).toBeInTheDocument();
  expect(
    within(panel).getByText("Απαντήσεις “Εύκολο” ή “Δύσκολο”."),
  ).toBeInTheDocument();
  expect(
    [...panel.querySelectorAll(".summary-counts dt")].map(
      (el) => el.textContent,
    ),
  ).toEqual([copy.el.again, copy.el.hard, copy.el.easy]);
  expect(
    [...panel.querySelectorAll(".summary-counts dd")].map(
      (el) => el.textContent,
    ),
  ).toEqual(["2", "1", "2"]);
  const toggle = within(panel).getByText("Θέλουν λίγη εξάσκηση · 3 κάρτες");
  const details = toggle.closest("details");
  expect(details).not.toHaveAttribute("open");
  expect(within(details).getByText("la casa")).not.toBeVisible();
  expect(details.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  await user.click(toggle);
  expect(details).toHaveAttribute("open");
  const cards = within(details).getAllByRole("listitem");
  expect(cards).toHaveLength(3);
  practiceSummaryCards.forEach((card, index) => {
    expect(within(cards[index]).getByText(card.snapshot.italian)).toBeVisible();
    expect(within(cards[index]).getByText(card.snapshot.greek)).toBeVisible();
    expect(within(cards[index]).getByText(copy.el[card.rating])).toBeVisible();
  });
  await user.click(toggle);
  expect(details).not.toHaveAttribute("open");
  expect(
    within(panel).getByRole("button", { name: copy.el.practiceAgain }),
  ).toHaveClass("primary");
  expect(
    within(panel).getByRole("link", { name: copy.el.returnHome }),
  ).toHaveAttribute("href", "/");
  expect(
    within(panel).getByRole("link", { name: copy.el.returnHome }),
  ).toHaveClass("secondary");
});

test.each([
  ["el", "Θέλει λίγη εξάσκηση · 1 κάρτα", "Θυμήθηκες το 100%"],
  ["en", "A little more practice · 1 card", "You recalled 100%"],
  ["it", "Un po’ di pratica in più · 1 scheda", "Hai ricordato il 100%"],
])(
  "summary uses singular card wording and translated percentages in %s",
  async (language, label, recall) => {
    const { panel } = await completeWithSummary(
      {
        total: 1,
        counts: { again: 0, hard: 1, easy: 0 },
        remembered: 100,
        needs_practice: [practiceSummaryCards[1]],
      },
      language,
    );
    expect(within(panel).getByText(label)).toBeInTheDocument();
    expect(within(panel).getByText(recall)).toBeInTheDocument();
  },
);

test.each([0, 1])(
  "summary hides an empty card list with %s reviews and avoids unmeasured percentages",
  async (total) => {
    const { panel } = await completeWithSummary({
      total,
      counts: { again: 0, hard: 0, easy: total },
      remembered: total ? 100 : 0,
      needs_practice: [],
    });
    expect(panel.querySelector("details")).not.toBeInTheDocument();
    expect(within(panel).queryByText(/NaN/)).not.toBeInTheDocument();
    if (!total) {
      expect(within(panel).getByText(copy.el.noReviews)).toBeVisible();
      expect(within(panel).queryByText(/%/)).not.toBeInTheDocument();
    } else {
      expect(within(panel).getByText("Θυμήθηκες το 100%")).toBeVisible();
    }
  },
);

test.each([
  "/practice",
  "/practice?mode=difficult&direction=italian_to_greek",
  "/practice?mode=difficult",
])(
  "direct URL %s uses the owned learner and ignores stale device IDs",
  async (path) => {
    localStorage.setItem("notebook-profile", "someone-else");
    server.use(
      http.get("*/api/profiles/f/difficult-entries", () =>
        HttpResponse.json([]),
      ),
    );
    openPractice(path);
    expect(await screen.findByText("Foteini")).toBeVisible();
    expect(screen.queryByLabelText(copy.en.profile)).not.toBeInTheDocument();
    if (path.includes("difficult"))
      expect(
        await screen.findByRole("radio", {
          name: copy.en.setupDifficultPractice,
          exact: true,
        }),
      ).toBeChecked();
    expect(localStorage.getItem("notebook-profile")).toBe("someone-else");
  },
);

test("practice waits for profiles and keeps request errors separate from an empty list", async () => {
  localStorage.setItem("notebook-profile", "f");
  let finish;
  const response = new Promise((resolve) => {
    finish = resolve;
  });
  server.use(
    http.get("*/api/profiles", async () => {
      await response;
      return HttpResponse.json(
        { error: { code: "service_unavailable" } },
        { status: 503 },
      );
    }),
  );
  openPractice("/practice?mode=difficult");
  expect(await screen.findByRole("status")).toHaveTextContent(copy.en.loading);
  expect(
    screen.queryByText(copy.en.practiceChooseProfile),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: copy.en.createProfile }),
  ).not.toBeInTheDocument();
  finish();
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(
    screen.queryByText(copy.en.homeCreateProfileHint),
  ).not.toBeInTheDocument();
  server.use(http.get("*/api/profiles", () => HttpResponse.json([])));
  await userEvent.click(screen.getByRole("button", { name: copy.en.retry }));
  expect(await screen.findByText(copy.en.requestProfile)).toBeVisible();
  expect(screen.queryByLabelText(copy.en.profile)).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: copy.en.createProfile }),
  ).not.toBeInTheDocument();
});

test.each(["start", "reveal", "review"])(
  "server rejects a deleted learner during %s",
  async (stage) => {
    localStorage.setItem("notebook-profile", "f");
    openPractice();
    const user = userEvent.setup();
    await screen.findByRole("button", { name: copy.en.startPractice });
    if (stage !== "start") {
      await user.click(
        screen.getByRole("button", { name: copy.en.startPractice }),
      );
      await screen.findByRole("button", { name: copy.en.tapToReveal });
    }
    if (stage === "review") {
      await user.click(
        screen.getByRole("button", { name: copy.en.tapToReveal }),
      );
      await screen.findByText("la casa");
    }
    let writes = 0;
    const rejected = () => {
      writes++;
      return HttpResponse.json(
        { error: { code: "profile_not_found" } },
        { status: 404 },
      );
    };
    server.use(
      http.get("*/api/profiles", () => HttpResponse.json([])),
      http.post("*/api/sessions", rejected),
      http.post("*/api/sessions/s/cards/0/reveal", rejected),
      http.post("*/api/sessions/s/cards/0/reviews", rejected),
    );
    await user.click(
      screen.getByRole("button", {
        name:
          stage === "start"
            ? copy.en.startPractice
            : stage === "reveal"
              ? copy.en.tapToReveal
              : copy.en.hard,
      }),
    );
    expect(await screen.findByText(copy.en.requestProfile)).toBeVisible();
    expect(writes).toBe(1);
    expect(
      screen.queryByRole("button", { name: copy.en.hard }),
    ).not.toBeInTheDocument();
  },
);

test("practice writes do not refetch the profile", async () => {
  openPractice();
  const user = userEvent.setup();
  await screen.findByRole("button", { name: copy.en.startPractice });
  let profileReads = 0;
  server.use(
    http.get("*/api/profiles", () => {
      profileReads++;
      return HttpResponse.json([{ id: "f" }]);
    }),
  );
  await user.click(screen.getByRole("button", { name: copy.en.startPractice }));
  await user.click(
    await screen.findByRole("button", { name: copy.en.tapToReveal }),
  );
  await screen.findByText("la casa");
  await user.click(screen.getByRole("button", { name: copy.en.hard }));
  await screen.findByRole("heading", { name: copy.en.sessionSummary });
  expect(profileReads).toBe(0);
  expect(saves).toEqual([{ direction: "greek_to_italian", rating: "hard" }]);
});

test("backend learner rejection stops practice without offering another learner", async () => {
  openPractice();
  const user = userEvent.setup();
  await user.click(
    await screen.findByRole("button", { name: copy.en.startPractice }),
  );
  await user.click(
    await screen.findByRole("button", { name: copy.en.tapToReveal }),
  );
  await screen.findByText("la casa");
  server.use(
    http.post("*/api/sessions/s/cards/0/reviews", () =>
      HttpResponse.json(
        { error: { code: "profile_not_found" } },
        { status: 404 },
      ),
    ),
  );
  await user.click(screen.getByRole("button", { name: copy.en.hard }));
  expect(await screen.findByText(copy.en.requestProfile)).toBeVisible();
  expect(screen.queryByLabelText(copy.en.profile)).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.en.practiceRetry }),
  ).not.toBeInTheDocument();
});

test("failed review preserves the card for an identical retry", async () => {
  localStorage.setItem("notebook-profile", "f");
  openPractice();
  const user = userEvent.setup();
  await user.click(
    await screen.findByRole("button", { name: copy.en.startPractice }),
  );
  await user.click(
    await screen.findByRole("button", { name: copy.en.tapToReveal }),
  );
  await screen.findByText("la casa");
  server.use(
    http.post("*/api/sessions/s/cards/0/reviews", () =>
      HttpResponse.json(
        { error: { code: "service_unavailable" } },
        { status: 503 },
      ),
    ),
  );
  await user.click(screen.getByRole("button", { name: copy.en.hard }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    copy.en.errors.service_unavailable,
  );
  expect(saves).toEqual([]);
  expect(screen.getByText("la casa")).toBeVisible();
  server.use(
    http.post("*/api/sessions/s/cards/0/reviews", async ({ request }) => {
      saves.push(await request.json());
      return HttpResponse.json({});
    }),
  );
  await user.click(screen.getByRole("button", { name: copy.en.practiceRetry }));
  expect(
    await screen.findByRole("heading", { name: copy.en.sessionSummary }),
  ).toBeVisible();
  expect(saves).toEqual([{ direction: "greek_to_italian", rating: "hard" }]);
});

test("practice labels saved public Collections and drops a withdrawn selection", async () => {
  const saved = {
    id: "saved",
    name: "Greetings",
    can_edit: false,
    saved: true,
    visibility: "published",
    owner_name: "Alba",
  };
  const discoverable = { ...saved, id: "other", name: "Other", saved: false };
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  server.use(
    http.get("*/api/collections", () =>
      HttpResponse.json([saved, discoverable]),
    ),
  );
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Practice text={copy.en} csrf="csrf" onLocked={() => {}} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const user = userEvent.setup();
  await user.click(
    await screen.findByRole("radio", {
      name: "Selected collections",
      exact: true,
    }),
  );
  const selection = await screen.findByRole("checkbox", {
    name: "Greetings · By Alba",
  });
  expect(
    screen.queryByRole("checkbox", { name: "Other · By Alba" }),
  ).toBeNull();
  await user.click(selection);
  expect(selection).toBeChecked();
  act(() => client.setQueryData(["collections"], [discoverable]));
  await waitFor(() =>
    expect(
      screen.queryByRole("checkbox", { name: "Greetings · By Alba" }),
    ).toBeNull(),
  );
  expect(screen.getByRole("button", { name: "Start practice" })).toBeDisabled();
});

test("a generic URL direction initializes the pair, direction and card languages", async () => {
  let payload;
  server.use(
    http.post("*/api/sessions", async ({ request }) => {
      payload = await request.json();
      return HttpResponse.json({
        id: "s",
        available: 1,
        requested_size: 25,
        cards: [
          {
            position: 0,
            snapshot: {
              source_language: "en",
              target_language: "da",
              source_text: "house",
              target_text: "hus",
              word_type: "noun",
            },
          },
        ],
      });
    }),
  );
  openPractice("/practice?pair=da-en&direction=en_to_da");
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  expect(screen.getByRole("combobox", { name: "Language pair" })).toHaveValue(
    "Danish ↔ English",
  );
  expect(
    screen.getByRole("radio", { name: "English → Danish", exact: true }),
  ).toBeChecked();
  expect(
    screen.getAllByRole("radio", { name: /→/ }).map((input) => input.labels[0].textContent),
  ).toEqual(["Danish → English", "English → Danish"]);
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  expect(payload).toEqual({
    profile_id: "f",
    direction: "en_to_da",
    size: 25,
  });
  expect(await screen.findByText("house")).toHaveAttribute("lang", "en");
  await user.click(
    await screen.findByRole("button", { name: "Tap to reveal answer" }),
  );
  expect(await screen.findByText("hus")).toHaveAttribute("lang", "da");
});

test("the pair picker searches language codes and native names with the keyboard", async () => {
  let payload;
  server.use(
    http.post("*/api/sessions", async ({ request }) => {
      payload = await request.json();
      return HttpResponse.json({
        id: "s",
        available: 1,
        requested_size: 25,
        cards: [
          {
            position: 0,
            snapshot: {
              source_language: "da",
              target_language: "en",
              source_text: "hus",
              target_text: "house",
            },
          },
        ],
      });
    }),
  );
  openPractice();
  const user = userEvent.setup();
  const pair = await screen.findByRole("combobox", { name: "Language pair" });
  await user.click(pair);
  await user.type(pair, "dansk");
  await user.click(
    await screen.findByRole("option", { name: /Danish ↔ English/ }),
  );
  expect(pair).toHaveValue("Danish ↔ English");
  expect(
    screen.getByRole("radio", { name: "Danish → English", exact: true }),
  ).toBeChecked();
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  expect(payload.direction).toBe("da_to_en");
});

test("a valid stored non-legacy RTL selection is not reset by the profile default", async () => {
  server.use(
    http.get("*/api/practice/available-pairs", () =>
      HttpResponse.json({
        pairs: [
          {
            key: "ar-fa",
            languages: ["ar", "fa"],
            directions: ["ar_to_fa", "fa_to_ar"],
          },
        ],
      }),
    ),
  );
  localStorage.setItem(
    "lexi-practice-selection",
    JSON.stringify({ pair: "ar-fa", direction: "fa_to_ar" }),
  );
  openPractice();
  expect(
    await screen.findByRole("combobox", { name: "Language pair" }),
  ).toHaveValue("Arabic ↔ Persian");
  expect(
    screen.getByRole("radio", { name: "Persian → Arabic", exact: true }),
  ).toBeChecked();
  expect(
    screen.getAllByRole("radio", { name: /→/ }).map((input) => input.labels[0].textContent),
  ).toEqual(["Arabic → Persian", "Persian → Arabic"]);
});

test("an unavailable stored pair falls back without overwriting the preference", async () => {
  const preferred = JSON.stringify({ pair: "da-en", direction: "en_to_da" });
  localStorage.setItem("lexi-practice-selection", preferred);
  server.use(
    http.get("*/api/practice/available-pairs", () =>
      HttpResponse.json({ pairs: availablePairs.pairs.slice(0, 1) }),
    ),
  );
  openPractice();
  await waitFor(() =>
    expect(
      screen.getByRole("radio", { name: "Greek → Italian" }),
    ).toBeChecked(),
  );
  expect(screen.queryByRole("radio", { name: "English → Danish" })).toBeNull();
  expect(localStorage.getItem("lexi-practice-selection")).toBe(preferred);
});

test("a fresh learner starts on the accessible collection when the profile default has no cards", async () => {
  server.use(
    http.get("*/api/practice/available-pairs", () =>
      HttpResponse.json({ pairs: availablePairs.pairs.slice(1) }),
    ),
    http.get("*/api/collections", () =>
      HttpResponse.json([
        {
          id: "danish",
          name: "Danish",
          source_language: "en",
          target_language: "da",
        },
      ]),
    ),
  );
  openPractice();
  await waitFor(() =>
    expect(
      screen.getByRole("radio", { name: "English → Danish" }),
    ).toBeChecked(),
  );
  expect(screen.getByRole("button", { name: "Start practice" })).toBeEnabled();
});

test("pair availability exposes localized loading, error and empty states", async () => {
  server.use(
    http.get("*/api/practice/available-pairs", async () => {
      await delay(150);
      return HttpResponse.json({ pairs: [] });
    }),
  );
  openPractice();
  const user = userEvent.setup();
  const pair = await screen.findByRole("combobox", { name: "Language pair" });
  await user.click(pair);
  expect(await screen.findByText(copy.en.setupLoadingPairs)).toBeVisible();
  await waitFor(() =>
    expect(
      screen.queryByText(copy.en.setupLoadingPairs),
    ).not.toBeInTheDocument(),
  );
  expect(
    within(screen.getByRole("listbox")).getByText(copy.en.setupNoPairs),
  ).toBeVisible();
  expect(screen.getByRole("button", { name: "Start practice" })).toBeDisabled();
});

test("pair availability failure shows a localized error in the picker", async () => {
  server.use(
    http.get("*/api/practice/available-pairs", () =>
      HttpResponse.json(
        { error: { code: "service_unavailable" } },
        { status: 503 },
      ),
    ),
  );
  openPractice();
  const user = userEvent.setup();
  const pair = await screen.findByRole("combobox", { name: "Language pair" });
  await user.click(pair);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    copy.en.setupPairsError,
  );
});

test("collection filters follow the unordered pair and clear incompatible choices", async () => {
  let payload;
  server.use(
    http.get("*/api/collections", () =>
      HttpResponse.json([
        { id: "legacy", name: "Legacy" },
        {
          id: "danish",
          name: "Danish",
          source_language: "en",
          target_language: "da",
          visibility: "private",
          can_edit: true,
        },
        {
          id: "persian",
          name: "Persian",
          source_language: "ar",
          target_language: "fa",
          visibility: "published",
          saved: true,
          can_edit: false,
        },
      ]),
    ),
    http.post("*/api/sessions", async ({ request }) => {
      payload = await request.json();
      return HttpResponse.json(
        { error: { code: "no_matches" } },
        { status: 409 },
      );
    }),
  );
  openPractice("/practice?pair=da-en&direction=en_to_da");
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(
    screen.getByRole("radio", { name: "Selected collections", exact: true }),
  );
  expect(await screen.findByLabelText("Danish")).toBeInTheDocument();
  expect(screen.queryByLabelText("Legacy")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Persian")).not.toBeInTheDocument();
  await user.click(screen.getByLabelText("Danish"));
  const pair = screen.getByRole("combobox", { name: "Language pair" });
  await user.click(pair);
  await user.type(pair, "Greek");
  await user.click(
    await screen.findByRole("option", { name: /Greek ↔ Italian/ }),
  );
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(payload.direction).toBe("greek_to_italian");
  expect(payload.collection_ids).toBeUndefined();
});

test("difficult and mixed modes carry the selected generic pair direction", async () => {
  const payloads = [];
  server.use(
    http.get("*/api/profiles/f/difficult-entries", () =>
      HttpResponse.json([
        { id: "e", source_text: "house", target_text: "hus" },
      ]),
    ),
    http.post("*/api/sessions", async ({ request }) => {
      payloads.push(await request.json());
      return HttpResponse.json({
        id: "s",
        available: 1,
        requested_size: 25,
        cards: [
          {
            position: 0,
            snapshot: { source_language: "en", target_language: "da" },
          },
        ],
      });
    }),
  );
  openPractice("/practice?pair=da-en&direction=en_to_da");
  const user = userEvent.setup();
  await screen.findByText("Foteini");
  await user.click(
    screen.getByRole("radio", { name: "Difficult cards", exact: true }),
  );
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  await screen.findByRole("button", { name: "Tap to reveal answer" });
  expect(payloads[0]).toMatchObject({
    direction: "en_to_da",
    mode: "difficult",
  });
  await user.click(
    screen.getByRole("button", { name: "Finish and see summary" }),
  );
  await screen.findByRole("heading", { name: "Session summary" });
  await user.click(screen.getByRole("button", { name: "Practice Again" }));
  await user.click(
    screen.getByRole("radio", { name: "Mixed practice", exact: true }),
  );
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  await screen.findByRole("button", { name: "Tap to reveal answer" });
  expect(payloads[1]).toMatchObject({ direction: "en_to_da", mode: "mixed" });
});

test("summary rows use each review's direction, not the session's initial direction", async () => {
  const { user, panel } = await completeWithSummary(
    {
      total: 2,
      counts: { again: 1, hard: 1, easy: 0 },
      remembered: 0,
      needs_practice: [
        {
          id: "forward",
          direction: "en_to_da",
          snapshot: {
            source_language: "en",
            target_language: "da",
            source_text: "house",
            target_text: "hus",
          },
          rating: "again",
        },
        {
          id: "reverse",
          direction: "da_to_en",
          snapshot: {
            source_language: "en",
            target_language: "da",
            source_text: "house",
            target_text: "hus",
          },
          rating: "hard",
        },
      ],
    },
    "en",
  );
  const toggle = within(panel).getByText("A little more practice · 2 cards");
  await user.click(toggle);
  const rows = within(toggle.closest("details")).getAllByRole("listitem");
  expect(within(rows[0]).getByText("English → Danish")).toBeVisible();
  expect(within(rows[0]).getByText("house")).toHaveAttribute("lang", "en");
  expect(within(rows[1]).getByText("Danish → English")).toBeVisible();
  expect(within(rows[1]).getByText("hus")).toHaveAttribute("lang", "da");
});

test("a pair-only URL resolves an explicit registered direction without a Base/Learning guess", async () => {
  openPractice("/practice?pair=da-en");
  expect(
    await screen.findByRole("combobox", { name: "Language pair" }),
  ).toHaveValue("Danish ↔ English");
  expect(
    screen.getByRole("radio", { name: "Both directions", exact: true }),
  ).toBeChecked();
  expect(
    screen.queryByRole("radio", { name: "Greek → Italian", exact: true }),
  ).not.toBeInTheDocument();
});

test("Both directions resumes the first unreviewed card and keeps its setup for Practice Again", async () => {
  const path = "/practice?pair=da-en";
  const group = {
    id: "danish",
    name: "Danish basics",
    source_language: "en",
    target_language: "da",
  };
  const cards = [
    ["en_to_da", "house", "hus"],
    ["en_to_da", "book", "bog"],
    ["da_to_en", "dog", "hund"],
  ].map(([direction, source_text, target_text], position) => ({
    position,
    direction,
    snapshot: {
      source_language: "en",
      target_language: "da",
      source_text,
      target_text,
    },
  }));
  const session = {
    id: "s",
    profile_id: "f",
    requested_size: 25,
    direction: "da_to_en",
    direction_mode: "both",
    cards,
  };
  let payload;
  server.use(
    http.get("*/api/collections", () => HttpResponse.json([group])),
    http.post("*/api/sessions", async ({ request }) => {
      payload = await request.json();
      return HttpResponse.json(session, { status: 201 });
    }),
    http.get("*/api/sessions/s", () => HttpResponse.json({
      ...session,
      cards: [{ ...cards[0], reviewed: true }, ...cards.slice(1)],
    })),
  );

  const view = openPractice(path);
  const user = userEvent.setup();
  expect(await screen.findByRole("radio", { name: "Both directions" })).toBeChecked();
  expect(screen.getByRole("radio", { name: "All my Danish–English cards" })).toBeChecked();
  await user.click(screen.getByRole("radio", { name: "Selected collections" }));
  await user.click(await screen.findByRole("checkbox", { name: "Danish basics" }));
  await user.click(screen.getByRole("radio", { name: "Mixed practice" }));
  await user.click(screen.getByRole("button", { name: "Start practice" }));
  expect(payload).toMatchObject({
    direction_mode: "both", collection_ids: ["danish"], mode: "mixed",
  });
  expect(await screen.findByText("house")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Reverse this card" }));
  expect(screen.getByText("hus")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Tap to reveal answer" }));
  await user.click(screen.getByRole("button", { name: "Easy" }));
  expect(await screen.findByText("book")).toBeInTheDocument();
  expect(saves).toEqual([{ direction: "da_to_en", rating: "easy" }]);

  view.unmount();
  openPractice(path);
  expect(await screen.findByText("book")).toBeInTheDocument();
  expect(screen.getByText(/2 \/ 3/)).toBeInTheDocument();
  expect(screen.queryByText("house")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Finish and see summary" }));
  expect(await screen.findByText("Danish ↔ English")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Practice Again" }));
  expect(await screen.findByRole("radio", { name: "Both directions" })).toBeChecked();
  expect(screen.getByRole("radio", { name: "Mixed practice" })).toBeChecked();
  expect(await screen.findByRole("checkbox", { name: "Danish basics" })).toBeChecked();
});
