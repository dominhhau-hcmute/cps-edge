permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { (!context.atHome) && context.minute <= 720 };
