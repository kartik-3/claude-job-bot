export const STATUSES = [
  'new', 'evaluated', 'should_apply', 'should_not_apply',
  'tailored', 'applied', 'needs_manual', 'blocked', 'error',
  'needs_referral', 'asked_referral', 'applied_with_referral',
  'reached_out',
]

// Typed confirmations — must match APPLY_CONFIRM / CLEAR_CONFIRM in dashboard/views.py
export const APPLY_CONFIRM = 'SUBMIT'
export const CLEAR_CONFIRM = 'DELETE'
