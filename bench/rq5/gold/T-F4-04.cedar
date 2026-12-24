permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { (!context.atHome) && context.minute >= 420 && context.minute < 1260 };
