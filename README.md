# sHades

### Your community. Your network. No central platform required.

sHades is an open-source, self-hostable communications platform built on [Reticulum](https://reticulum.network/), a networking stack designed for decentralized and resilient communication.

It brings together the things you'd expect from a modern community platform — chat rooms, private messaging, voice conversations, member management and shared content — without making a centralized internet service the foundation everything depends on.

Instead, sHades uses Reticulum to connect independently operated community hubs and their members. It is designed for networks where connectivity, infrastructure and ownership shouldn't be dictated by a single service provider.

Think of it as a place to build communities, communicate, share things and create together, even when the conventional internet isn't the only network available.

## What can you do with it?

### Communities and conversations

Create or join communities (called *guilds* in sHades), each with its own members, channels and administrators.

- Persistent text channels for group conversations.
- Message editing, deletion and reactions.
- Message history, search and unread indicators.
- Member lists and online presence.
- Private, person-to-person messaging.
- File and media sharing.
- Community invitations and membership controls.

### Private messaging

Not every conversation needs to involve a community server.

sHades supports direct messaging between users over LXMF. These conversations are handled by the clients themselves rather than routed through the community hub.

### Voice conversations

Communicate in real time with other members through voice rooms.

Audio is designed to travel directly between participants whenever possible, rather than requiring the community server to act as an audio relay.

### Your community is more than a chatroom

sHades also supports shared spaces that extend beyond conventional messaging.

**Community pages**

Create and publish pages within a community. These can contain formatted text, navigation, images, audio, video and interactive elements.

**Interactive applets**

Pages can host small interactive applications. These run on the visitor's device in a restricted sandbox, with permissions controlled by the community rather than granted automatically to arbitrary page content.

**Terminal channels**

Communities can host restricted, command-based interactive consoles for information and community operations. These are deliberately not unrestricted shell sessions.

### Community ownership and administration

Each community has its own administration and moderation controls.

- Member roles and configurable permissions.
- Channel-level access controls.
- Moderators and administrators.
- Bans, mutes and message moderation.
- Optional invitation-code registration.
- Community settings and administrative audit history.

## Built on Reticulum

Reticulum is the networking foundation underneath sHades.

Rather than treating the conventional internet as a requirement, Reticulum provides an independent way for devices and networks to communicate.

sHades builds its community and messaging functionality on top of that foundation using LXMF for messaging and Reticulum links for client/server communication.

This has some interesting consequences:

- Communities can operate their own infrastructure.
- Members aren't tied to a centralized messaging provider.
- Messages can use network propagation when a direct route isn't available.
- Private messages remain independent of community hubs.
- Different Reticulum-connected networks can provide connectivity without relying on a conventional centralized service.

You don't need to understand the underlying networking protocols to understand the purpose: **communication should belong to the people communicating, not to the infrastructure provider.**

## The application

sHades includes a graphical client built with Python and Kivy/KivyMD, targeting desktop and Android devices.

The interface brings together community navigation, channels, conversations, member lists, private messages, voice and shared pages in one application.

The project also includes the community server, setup utilities and the supporting infrastructure needed to operate a self-hosted community.

## Getting started

sHades is an actively developed project. Running it requires a working Python environment, its dependencies and Reticulum connectivity.

The main entry points are:

| Component | Entry point |
|---|---|
| Community server | `python3 sHades.py` |
| Client application | `python3 main.py` |
| Community setup | `python3 setup_sHades.py` |

The setup utility supports creating a new community hub or joining an existing one.

See the repository's setup scripts and dependency files for the current installation requirements.

## Project status

sHades is under active development. Features and interfaces are evolving, and the project should be considered experimental rather than a finished, production-ready replacement for established messaging platforms.

The goal is to build something useful, independent and extensible: a communications platform that communities can operate and make their own.

## Philosophy

The internet was supposed to connect people, not make them tenants of a handful of platforms.

sHades is an exploration of what community software can look like when networking, communication and ownership are treated as things that belong to their users.

No centralized platform required. No permission from a service provider needed.

Just people, their communities and a network.