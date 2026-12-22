import { Badge, Text } from '@fluentui/react-components'
import type { RequestFormSnapshotView } from '../types'

export function RequestFormAnswers({ form }: { form: RequestFormSnapshotView }) {
  const answers = new Map(form.answers.map(answer => [answer.questionId, answer.value]))
  return <section className="recorded-request-form" aria-label="Submitted governance answers">
    <h3>Submitted answers <Badge appearance="outline">Recorded form v{form.revision}</Badge></h3>
    <Text block>Historical evidence, unchanged by later form publication. Answers confer no authority.</Text>
    <dl>{form.questions.map(question => {
      const value = answers.get(question.id)
      const text = value === undefined ? 'Not provided' : question.kind === 'acknowledgment'
        ? value ? 'Acknowledged (self-reported)' : 'Not acknowledged'
        : typeof value === 'object' ? <ul>
          {value.optionIds.map(id => <li key={id}>{question.options.find(option => option.id === id)?.label ?? 'Recorded choice unavailable'}</li>)}
          {value.customText !== undefined && <li><strong>Other:</strong> {value.customText}</li>}
        </ul>
          : question.kind === 'singleChoice' ? question.options.find(option => option.id === value)?.label ?? 'Recorded choice unavailable'
            : String(value)
      return <div key={question.id}><dt>{question.label}{question.required ? ' (required)' : ' (optional)'}</dt>
        <dd>{question.helpText && <p>{question.helpText}</p>}{text}</dd></div>
    })}</dl>
    <Text>Acknowledgments are not proof of permission or data safety. Charge references are informational, not cost-center eligibility.</Text>
  </section>
}
