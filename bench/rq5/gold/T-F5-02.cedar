permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
);

permit (
  principal in Role::"hr",
  action == Action::"read",
  resource
);

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.minute >= 1320 || context.minute < 360 };
