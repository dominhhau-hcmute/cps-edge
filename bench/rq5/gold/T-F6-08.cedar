permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 420 && context.minute < 1140 };

permit (
  principal in Role::"customer",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && (!context.atHome) && context.minute >= 540 && context.minute < 1020 };
