permit (
  principal,
  action == Action::"read",
  resource
)
when { context.onCall };

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.minute >= 1260 || context.minute < 0 };
