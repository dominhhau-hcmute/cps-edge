permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { !context.atHome };

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.atHome };
