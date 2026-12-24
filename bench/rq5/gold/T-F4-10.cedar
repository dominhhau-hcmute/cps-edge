permit (
  principal in Role::"customer",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && (!context.atHome) && context.minute >= 540 && context.minute < 1020 };
