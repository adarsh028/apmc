# APMC Yard Trade: Demo Walkthrough (Phase 2 – Core Foundation)

This guide shows what is new in the **Yard Trade** module: gate inward, commission agents, yard lots, the stock ledger and stock corrections. It takes about **25–30 minutes**.

> **Scope.** Phase 2 of 7 is complete. Auctions, weighment, dispatch, payments, charges, dashboard and reports are **not built yet** (see [section 8](#8-not-built-yet-say-this-up-front)). The e-Seal walkthrough for the older modules is in [DEMO_README.md](DEMO_README.md).

---

## 1. Setup (once, before the demo)

```powershell
cd D:\Projects\apmc
$env:FLASK_APP = "run.py"
.\.venv\Scripts\flask db upgrade     # applies migration y1a0foundation (11 yard tables)
.\.venv\Scripts\flask seed           # adds yard roles, agents, locations, sample gate passes
.\.venv\Scripts\python run.py        # http://127.0.0.1:5000
```

- On a fresh machine you can use `flask init-db` and `flask seed` instead of `flask db upgrade`.
- If your database was seeded before this version, `flask seed` is also what creates the yard users. It skips accounts that already exist. It also adds the Rice and Jowar commodities.
- Open http://127.0.0.1:5000/auth/login.
- **Tip:** use two browser profiles or one normal and one private window. You will switch users, and the maker-checker step needs two people.

### Logins

Every account uses the password **`Demo@1234`**. No account has MFA turned on.

| Username | Role | Used for |
|---|---|---|
| `gateop` | Gate operator | Registers vehicles arriving at the gate |
| `agent1` / `agent2` / `agent3` | Commission agents | See only their own stock |
| `weigher` | Weighment operator | Only has `yard.view` and `yard.weigh`; sale weighment is a later phase |
| `officer` | APMC officer | Runs the yard: agents, locations, lots, corrections |
| `officer2` | APMC officer | Second person for approvals (maker-checker) |
| `farmer`, `farmer2`, `farmer3` | Farmers | See only their own lots |
| `accounts`, `auditor` | Accounts / auditor | Read-only view of yard data |
| `admin` | Administrator | Has every permission |

### Seeded data

| Item | Detail |
|---|---|
| Yard locations | A1, A2 (sheds), B1, B2 (platforms), C1 (godown) |
| `agent1` Shree Ganesh Adat | Authorised for A1, A2 |
| `agent2` Laxmi Commission Agency | Authorised for B1, B2 |
| `agent3` Annapurna Traders & Adat | Authorised for C1, A2 |
| Gate pass for `MH-12-AB-1234` | **One vehicle, 3 farmers, 4 lines, 3 agents.** Already received at the yard. |
| Gate pass for `MH-27-CD-5678` | Pickup, 8 bags of wheat. **Still registered, not received.** Use it in scene 4. |

---

## 2. The story in one minute

Until now each lot belonged to one farmer, one commodity and one seller. A real mandi yard is messier. **One truck arrives with produce from several farmers, in several commodities, for several commission agents.** The yard must know who holds what stock, where it sits, and the balance must always reconcile.

Yard Trade models exactly that: **gate pass → lots per farmer and commodity → agent custody → ledger-backed stock**.

---

## 3. Scene 1: Gate operator registers an arriving vehicle (≈5 min)

**Login:** `gateop`

1. In the sidebar, open **Yard Trade → Gate Inward**. You should see two passes, one received and one registered.
2. Click **Register inward** (`/yard/inward/new`).
3. Enter the vehicle: reg. no. `MH-14-XY-9999`, type Truck, driver name and phone, and an arrival time.
4. Add **multiple lines** with the *add row* control. For example:

   | Farmer | Commodity | Agent | Location | Bags | Bag weight (kg) |
   |---|---|---|---|---|---|
   | farmer | Wheat | agent1 | A1 | 10 | 50 |
   | farmer2 | Onion | agent2 | B1 | 6 | 50 |

5. Choose a variety if you wish. Varieties change with the commodity, and the location list changes with the agent.
6. Submit. A gate pass number is generated and the pass shows *Registered*.

**Talking points**
- The estimated quantity is worked out from bags × bag weight. It is an *estimate*, not stock yet.
- The location dropdown only lists locations **that agent is authorised for**. Try an unauthorised combination, for example agent1 with B1. It is rejected.
- Each form has a hidden idempotency key, so a double click or a refresh does not create a second pass.

## 4. Scene 2: Allocate and receive at the yard (≈4 min)

**Login:** `gateop`

1. Open the pass you just created.
2. Use **Allocate** on a line to change its agent or location.
3. Click **Receive**. Enter the actual location for each line if asked.
4. The pass moves to *Received*. **Lots are created, one per line, and stock is credited to the ledger.**

**Compare:** open the seeded pass `MH-12-AB-1234`, which shows what a finished multi-farmer, multi-agent arrival looks like. It has 4 lines:

| Farmer | Commodity | Agent |
|---|---|---|
| farmer | Wheat | agent1 |
| farmer | Jowar | agent2 |
| farmer2 | Rice | agent1 |
| farmer3 | Tur | agent3 |

Then open the second seeded pass `MH-27-CD-5678`. It is still *Registered*. This is where you can show **Cancel** with a reason, or receive it.

## 5. Scene 3: Yard lots, custody and stock (≈8 min)

**Login:** `officer`

1. Open **Yard Trade → Yard Lots**. Show the search and filters (commodity, agent, status, location).
2. Open one lot. Show:
   - the lot number, farmer, commodity, agent, location and quantity
   - **custody history**: every agent or location change is a recorded event
3. **Verify quantity.** Enter the re-weighed quantity in quintals, for example `5.2` against an estimate of `5.0`. The difference goes to the ledger.
4. **Update quality.** Set the variety and grade.
5. **Split the lot.** Split a lot into parts, for example 6 of the 10 bags into a new lot. Give a reason.
   - Try entering more bags than the lot has. You get a validation error.
6. **Transfer custody.** Move the lot to another agent or location, with a reason.
   - Try a location the target agent is not authorised for. It is refused.
   - Only the APMC can change the agent holding a lot. The agents themselves cannot.
   - Stock that is reserved or sold cannot change agent.
7. Open **Yard Trade → Yard Stock**. Show:
   - the per-lot balance
   - totals at the top
   - the **discrepancy** flag, which appears when the physical and book quantities differ

## 6. Scene 4: Stock corrections with maker-checker (≈4 min)

**Login (maker):** `officer`  →  **Yard Trade → Stock Corrections**

1. Pick an available lot. Choose a reason code (`LOSS`, `DAMAGE`, `SHRINKAGE`, `FOUND` or `CORRECTION`) and enter the quantity change. Add a reason and submit.
   - Loss, damage and shrinkage reduce stock, and *found* adds to it. The sign follows the reason code.
   - Only one pending correction is allowed per lot.
2. Now try to **approve it as the same user**. It is refused: *"The requester cannot approve their own stock correction."*
3. **Log in as `officer2`**, open the same page and **Approve**. A rejection needs a note.
4. Return to **Yard Stock**. The lot balance has changed, and the lot detail page shows the correction.

**Talking point:** stock is never edited directly. Every change is a **ledger entry**, and the ledger is **append-only**. Database triggers block updates and deletes, so history cannot be quietly rewritten.

## 7. Scene 5: Agents, locations and access control (≈6 min)

### 7a. Agent and location administration

**Login:** `officer`

1. **Yard Trade → Commission Agents.** Show the list with status and licence validity.
2. Open an agent. Show:
   - the status workflow (pending, approved, suspended and so on)
   - the **authorised locations** list, with *grant* and *revoke*
3. **Register agent** (`/agents/new`) creates the business profile and the login in one step.
4. **Yard Trade → Yard Locations** adds locations and toggles them active or inactive.
5. An agent whose licence has expired, or who is not approved, **does not appear in the gate-pass form**.

### 7b. Everyone sees only what they should

Log in as each of these and open **Yard Lots** and **Yard Stock**:

| Login | What they see |
|---|---|
| `agent1` | Only lots held by agent1 |
| `agent2` | Only agent2's lots, a different set |
| `farmer` | Only their own lots |
| `gateop` | Can register passes, but cannot see Stock Corrections or Commission Agents in the sidebar |
| `auditor` | Read-only |

An agent opening another agent's lot or pass URL gets a 404 or permission error, not just a hidden link.

## 8. Not built yet (say this up front)

| Area | Status |
|---|---|
| Yard auction with partial, multi-buyer sales | Phase 3 |
| Sale weighment, outward and dispatch passes, exit verification | Phase 4 |
| Solvency, buyer payments, farmer settlement, charges | Phase 5 |
| Yard dashboard, farmer traceability screen, 19 yard reports | Phase 6 |
| REST API and OpenAPI for yard, Hindi and Marathi strings | Phase 6 |
| Full end-to-end test scenarios | Phase 7 |

The `weigher` login exists but has nothing to do yet, because sale weighment is Phase 4. The gate pass has no printable outward pass yet.

---

## 9. Demo checklist and known caveats

- [ ] `flask db upgrade` and `flask seed` have run, and `gateop` can log in.
- [ ] The **Yard Trade** group appears in the sidebar for `officer`.
- [ ] The gate-pass form JavaScript (add rows, agent-dependent location list) **has not been browser-tested** per the progress notes. Run scene 1 once before presenting.
- [ ] If the Yard pages return an error, the migration probably has not been applied.
- [ ] The external systems (bank, SMS, KYC and so on) are simulated, as in the rest of the platform.

## 10. Test evidence

The full suite has **246 passing tests** (143 existing e-Seal and 103 new yard). `ruff check app tests` is clean. The migration was checked up, down and up again. Run `.\.venv\Scripts\pytest -q` to reproduce.

Further detail: [APMC_IMPLEMENTATION_PROGRESS.md](APMC_IMPLEMENTATION_PROGRESS.md) · [APMC_BUSINESS_RULES.md](APMC_BUSINESS_RULES.md) · [APMC_TEST_SCENARIOS.md](APMC_TEST_SCENARIOS.md)
