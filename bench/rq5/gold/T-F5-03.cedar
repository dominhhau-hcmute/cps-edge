permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.onCall };

forbid (
  principal in Role::"customer",
  action == Action::"read",
  resource
);
