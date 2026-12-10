import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'
import type { StateResult } from '@/api/types'
import { StateTable } from '@/pages/jobs/parts'

const CONF = '/etc/NetworkManager/conf.d/99-wifi-powersave-off.conf'
const state = (patch: Partial<StateResult>): StateResult => ({
  id: '',
  name: '',
  function: '',
  sls: 'aqua.utilities',
  result: null,
  changed: false,
  comment: '',
  changes: {},
  duration_ms: 1,
  ...patch,
})

// Rows of a real `state.apply aqua test=True` on lemon.
const LEMON: StateResult[] = [
  state({
    id: 'aqua-wifi-powersave-conf',
    name: CONF,
    function: 'file.managed',
    changed: true,
    comment: `The file ${CONF} is set to be changed\nNote: No changes made, actual changes may\nbe different due to other states.`,
    changes: { newfile: CONF },
  }),
  state({
    id: 'aqua-apt-update',
    name: 'apt-get update -q',
    function: 'cmd.run',
    changed: true,
    comment: 'Command "apt-get update -q" would have been executed',
    changes: { cmd: 'apt-get update -q' },
  }),
  state({
    id: 'aqua-ros-domain-environment',
    name: '/etc/environment',
    function: 'file.replace',
    changed: true,
    comment: 'Changes would have been made',
    changes: { diff: '--- \n+++ \n@@ -1,2 +1,3 @@\n LANG="en_US.UTF-8"\n+ROS_DOMAIN_ID=92\n' },
  }),
  state({
    id: 'aqua-jtop',
    name: 'jetson-stats',
    function: 'pip.installed',
    comment: 'Python package jetson-stats is set to be installed',
  }),
  state({
    id: 'aqua-docker',
    name: 'docker',
    function: 'group.present',
    comment: "The following group attributes are set to be changed:\naddusers: ['thaumas']\n",
  }),
  state({
    id: 'Docker: thaumas in the docker group',
    name: 'docker',
    function: 'group.present',
    result: true,
    comment: 'Group docker is present and up to date',
  }),
]

const rows = () => screen.getAllByRole('row').slice(1)

describe('StateTable', () => {
  it('says what every state would change, from its changes or only its comment', () => {
    render(
      <MemoryRouter>
        <StateTable states={LEMON} />
      </MemoryRouter>,
    )
    const [file, cmd, replace, pip, group, ok] = rows()
    // The state ID is the title; the function and name are under it.
    expect(within(ok!).getByText('Docker: thaumas in the docker group')).toHaveClass('font-medium')
    expect(within(pip!).getByText('pip.installed · jetson-stats · aqua.utilities')).toBeInTheDocument()
    // A would-change row says so even when changes is empty, and its comment says what.
    expect(within(pip!).getByText('would change')).toBeInTheDocument()
    expect(within(pip!).getByText('Python package jetson-stats is set to be installed')).toHaveClass('text-fg')
    expect(within(group!).getByText(/addusers: \['thaumas'\]/)).toHaveClass('whitespace-pre-wrap')
    // cmd.run's command and a file's diff as code; a new file from its changes.
    expect(within(cmd!).getByLabelText('Command')).toHaveTextContent('apt-get update -q')
    expect(within(replace!).getByLabelText('Diff')).toHaveTextContent('+ROS_DOMAIN_ID=92')
    expect(within(file!).getByText(/newfile/)).toBeInTheDocument()
    expect(within(file!).getAllByText(new RegExp(CONF)).length).toBeGreaterThan(1) // the comment and the tree
    // Nothing to do: the comment stays quiet.
    expect(within(ok!).queryByText('would change')).toBeNull()
    expect(within(ok!).getByText('Group docker is present and up to date')).toHaveClass('text-muted')
  })
})
