permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute >= 1080 || context.minute < 0 };
