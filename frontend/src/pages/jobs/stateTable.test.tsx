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

  it('colors a diff, and lists old → new changes as Salt means them', () => {
    render(
      <MemoryRouter>
        <StateTable
          states={[
            // file.replace on an existing file (lemon's `state.apply vehicle test=True`)
            state({
              id: 'ROS: ROS_DOMAIN_ID=92 in /etc/environment',
              name: '/etc/environment',
              function: 'file.replace',
              changed: true,
              comment: 'Changes would have been made',
              changes: {
                diff: '--- \n+++ \n@@ -1,2 +1,3 @@\n PATH="/usr/local/sbin:/usr/bin"\n-LANG="C"\n LANG="en_US.UTF-8"\n+ROS_DOMAIN_ID=92\n',
              },
            }),
            // file.serialize with merge_if_exists
            state({
              id: 'Docker: NVIDIA as the default runtime',
              name: '/etc/docker/daemon.json',
              function: 'file.serialize',
              changed: true,
              comment: 'Dataset will be serialized and stored into /etc/docker/daemon.json',
              changes: { diff: { 'default-runtime': { new: 'nvidia', old: '<_null_>' } } },
            }),
            state({
              id: 'aqua-utilities',
              name: 'aqua-utilities',
              function: 'pkg.installed',
              changed: true,
              comment: 'The following packages would be installed/updated: emacs, jq',
              changes: { emacs: { new: '1:27.1+1-3ubuntu5.2', old: '' }, jq: { new: '1.6-2.1ubuntu3.3', old: '1.6-2.1ubuntu3' } },
            }),
          ]}
        />
      </MemoryRouter>,
    )
    const [replace, serialize, pkg] = rows()
    const lines = [...within(replace!).getByLabelText('Diff').children].map((l) => [l.textContent, l.className])
    expect(lines).toEqual([
      ['--- ', 'text-muted'],
      ['+++ ', 'text-muted'],
      ['@@ -1,2 +1,3 @@', 'text-muted'],
      [' PATH="/usr/local/sbin:/usr/bin"', 'text-muted'],
      ['-LANG="C"', 'text-danger'],
      [' LANG="en_US.UTF-8"', 'text-muted'],
      ['+ROS_DOMAIN_ID=92', 'text-online'],
    ])
    expect(within(serialize!).getByRole('list', { name: 'Changed settings' })).toHaveTextContent('default-runtime: (not set) → nvidia')
    expect(within(pkg!).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'emacs: (not installed) → 1:27.1+1-3ubuntu5.2',
      'jq: 1.6-2.1ubuntu3 → 1.6-2.1ubuntu3.3',
    ])
  })
})
