// Greeter: a QObject with a property, a signal and an enum, for the kit's example binding.
#include "greeter.h"

Greeter::Greeter(QObject *parent) : QObject(parent) {}

QString Greeter::greeting() const { return m_greeting; }

void Greeter::setGreeting(const QString &greeting)
{
    if (greeting == m_greeting)
        return;
    m_greeting = greeting;
    Q_EMIT greetingChanged(m_greeting);
}

QString Greeter::greet(const QString &name, Style style)
{
    QString text = QStringLiteral("%1, %2").arg(m_greeting, name);
    if (style == Style::Loud)
        text = text.toUpper() + QLatin1Char('!');
    m_history.append(text);
    Q_EMIT greeted(text);
    return text;
}

QStringList Greeter::history() const { return m_history; }

int Greeter::count() const { return int(m_history.size()); }
