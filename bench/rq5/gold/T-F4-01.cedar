permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
);

forbid (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.atHome };
