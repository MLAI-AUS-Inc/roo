'use client';
import {NextIntlClientProvider} from 'next-intl';
import messages from './messages.json';
export default function Providers({children}) { return <NextIntlClientProvider locale="en" messages={messages}>{children}</NextIntlClientProvider>; }
