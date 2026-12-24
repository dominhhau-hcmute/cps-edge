permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
);

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.atHome };

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.minute >= 720 && context.minute < 780 };
