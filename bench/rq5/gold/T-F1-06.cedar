permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute >= 1320 || context.minute < 360 };
