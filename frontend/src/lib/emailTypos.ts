/**
 * Catch a mistyped mail provider before an account is provisioned to it (found live 2026-12-06: a tenant admin was
 * created as `…@gmaila.com`, so the set-password email went nowhere and the admin could not get in).
 *
 * Only the common consumer providers our tenants and their staff use are checked; a company's own domain is never
 * "corrected". The result is a suggestion for the person to accept, never an automatic change.
 */

const KNOWN_DOMAINS = [
  'gmail.com', 'googlemail.com', 'yahoo.com', 'ymail.com', 'outlook.com', 'hotmail.com', 'live.com', 'msn.com',
  'icloud.com', 'me.com', 'aol.com', 'mail.com', 'proton.me', 'protonmail.com', 'zoho.com',
  'qq.com', '163.com', '126.com', 'sina.com', 'foxmail.com', 'yahoo.co.uk',
]

/** Optimal string alignment distance: edits, plus a swap of two neighbouring letters counted as one. */
function editDistance(a: string, b: string): number {
  const d: number[][] = Array.from({ length: a.length + 1 }, (_, i) => [i, ...Array<number>(b.length).fill(0)])
  for (let j = 1; j <= b.length; j++) d[0]![j] = j
  for (let i = 1; i <= a.length; i++) {
    for (let j = 1; j <= b.length; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1
      let best = Math.min(d[i - 1]![j]! + 1, d[i]![j - 1]! + 1, d[i - 1]![j - 1]! + cost)
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) best = Math.min(best, d[i - 2]![j - 2]! + 1)
      d[i]![j] = best
    }
  }
  return d[a.length]![b.length]!
}

/**
 * Suggest the address the person probably meant, or `null` when it looks right.
 *
 * @param email - the address as typed.
 * @returns the address with its provider corrected (`ada@gmaila.com` → `ada@gmail.com`), or `null`.
 */
export function suggestEmail(email: string): string | null {
  const at = email.trim().lastIndexOf('@')
  if (at < 1) return null
  const local = email.trim().slice(0, at)
  const domain = email.trim().slice(at + 1).toLowerCase()
  if (!domain.includes('.') || KNOWN_DOMAINS.includes(domain)) return null
  let best: { domain: string; distance: number } | null = null
  for (const known of KNOWN_DOMAINS) {
    // One slip, or two for the long names (hotmail.com): more on a short name would match half of all company domains.
    const allowed = known.length >= 10 ? 2 : 1
    const distance = editDistance(domain, known)
    if (distance <= allowed && (best === null || distance < best.distance)) best = { domain: known, distance }
  }
  return best ? `${local}@${best.domain}` : null
}

/** Whether two addresses are the same mailbox as far as a person retyping it is concerned (case and spaces ignored). */
export function sameEmail(a: string, b: string): boolean {
  return a.trim().toLowerCase() === b.trim().toLowerCase()
}
