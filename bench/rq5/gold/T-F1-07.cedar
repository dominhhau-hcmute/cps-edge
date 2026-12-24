permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute >= 510 && context.minute <= 720 };
