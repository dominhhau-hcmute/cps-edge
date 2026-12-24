permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" };

forbid (
  principal in Role::"customer",
  action == Action::"read",
  resource
)
when { context.atHome };

permit (
  principal in Role::"customer",
  action == Action::"read",
  resource
)
when { context.onCall };
