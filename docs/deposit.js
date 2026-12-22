/* What protects a new-home deposit in Ontario. Rules only, no page code, so tests can run it in node.
   Checked December 22, 2026 against R.R.O. 1990, Reg. 892 (ss. 2.1, 4.7, 4.9, 6 and 6.1) and the
   Condominium Act, 1998 (s. 81). Nothing refreshes this file: recheck it when those change. */
'use strict';

const DEPOSIT_RULES = {
  checked: '2026-12-22',
  registerFrom: '2026-04-01',      // freehold agreements signed from here must be registered with Tarion
  registerDays: 45,
  lateFundFrom: '2027-01-01',      // ...and from here, missing that can cut the coverage
  lateFund: 15000000,              // shared each year by everyone who registered late or not at all
  claimDeadlineFrom: '2026-04-01', // agreements signed from here: claim within a year of the agreement ending
  coolingOffFrom: '2028-01-01',    // freehold 10-day cooling-off right
  condo: 20000,
};

// Dates are ISO strings (YYYY-MM-DD), which sort and compare as text.
function addDays(iso, n) {
  const [y, m, d] = iso.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10);
}

// The most Tarion pays for a freehold deposit (s. 6 (1) and 6.1 (2)).
function freeholdLimit(price, signed) {
  if (signed < '2003-02-01') return 20000;
  if (signed < '2018-01-01') return 40000;
  return Math.max(60000, Math.min(price * 0.1, 100000));
}
// The most Tarion pays when a builder doesn't finish a home on the owner's own land (s. 6 (1)).
function ownLandLimit(signed) { return signed < '2003-02-01' ? 20000 : 40000; }

/* type: 'f' freehold, 'c' condo unit, 'l' built on the buyer's own land.
   paid: everything paid to the builder so far (for 'l', what's paid beyond the work done).
   registered: signed up with Tarion within 45 days. today: ISO date. */
function depositCoverage({ type, price = 0, paid = 0, signed, registered = false, today = signed }) {
  const limit = type === 'c' ? DEPOSIT_RULES.condo : type === 'l' ? ownLandLimit(signed) : freeholdLimit(price, signed);
  const covered = Math.min(paid, limit);
  const out = { limit, covered, gap: paid - covered, trust: type === 'c' ? paid : 0, register: null,
    yearToClaim: type !== 'l' && signed >= DEPOSIT_RULES.claimDeadlineFrom };
  if (type === 'f' && signed >= DEPOSIT_RULES.registerFrom) {
    const by = addDays(signed, DEPOSIT_RULES.registerDays);
    out.register = {
      by,
      state: registered ? 'done' : today <= by ? 'open' : 'late',
      cutsCoverage: signed >= DEPOSIT_RULES.lateFundFrom,   // does being late matter to the amount?
    };
  }
  return out;
}

// A late registrant's share when a year's late claims add up to more than the fund (s. 4.9 (4)).
function lateShare(amount, yearTotal) {
  return yearTotal > DEPOSIT_RULES.lateFund ? amount * DEPOSIT_RULES.lateFund / yearTotal : amount;
}

if (typeof module !== 'undefined') module.exports = { DEPOSIT_RULES, addDays, freeholdLimit, ownLandLimit, depositCoverage, lateShare };
