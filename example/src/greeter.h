// Greeter: a QObject with a property, a signal and an enum, for the kit's example binding.
#pragma once

#include <QObject>
#include <QString>
#include <QStringList>

class Greeter : public QObject
{
    Q_OBJECT
    Q_PROPERTY(QString greeting READ greeting WRITE setGreeting NOTIFY greetingChanged)

public:
    enum class Style { Plain, Loud };
    Q_ENUM(Style)

    explicit Greeter(QObject *parent = nullptr);

    QString greeting() const;
    void setGreeting(const QString &greeting);

    //! Greets <name>, emits greeted() and counts the call.
    QString greet(const QString &name, Style style = Style::Plain);
    QStringList history() const;
    int count() const;

Q_SIGNALS:
    void greetingChanged(const QString &greeting);
    void greeted(const QString &text);

private:
    QString m_greeting = QStringLiteral("Hello");
    QStringList m_history;
};
