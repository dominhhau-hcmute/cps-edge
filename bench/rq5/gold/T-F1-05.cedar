permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute >= 840 && context.minute < 1320 };
