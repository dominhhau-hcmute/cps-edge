permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" };

permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "off" && context.onCall };

permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "off" && (!context.atHome) };
